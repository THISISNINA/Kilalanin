/**
 * dashboard.js — Kilalanin Enterprise Screening Console (SPA controller)
 *
 * All screening data & matching logic live on the backend. This file only:
 *  - drives the single-page navigation (Workspace / Case Management / Analytics),
 *  - mounts reusable UI components (searchable country combobox, smart DOB picker),
 *  - validates + submits screening forms to the API,
 *  - renders results with conditional disposition logic and token highlighting,
 *  - renders the case ledger + filters and the analytics dashboard.
 *
 * It talks to the backend exclusively through window.KilalaninAPI (shared/api-client.js),
 * which attaches `Authorization: Bearer <token>` to every request. No contract changes.
 */
(function () {
  "use strict";

  // Utilities
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const API = window.KilalaninAPI;

  function escapeHtml(s) {
    const d = document.createElement("div");
    d.textContent = s == null ? "" : String(s);
    return d.innerHTML;
  }

  function toast(msg, kind = "") {
    const wrap = $("#toastWrap");
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity .3s";
      setTimeout(() => el.remove(), 300);
    }, 3800);
  }

  function relTime(raw) {
    if (!raw) return "just now";
    const iso = raw.includes("T") ? raw : raw.replace(" ", "T") + "Z";
    const then = new Date(iso).getTime();
    if (isNaN(then)) return raw;
    const secs = Math.max(0, Math.floor((Date.now() - then) / 1000));
    if (secs < 45) return "just now";
    const mins = Math.floor(secs / 60);
    if (mins < 60) return mins + (mins === 1 ? " min ago" : " mins ago");
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return hrs + (hrs === 1 ? " hr ago" : " hrs ago");
    const days = Math.floor(hrs / 24);
    if (days < 30) return days + (days === 1 ? " day ago" : " days ago");
    return fmtDate(raw);
  }

  // promise-based modal: resolves with the entered text, {status, reason} when statusOptions is set,
  // true (confirm), or null (cancel) — replaces window.prompt
  function openModal({ title, body, confirmText = "Confirm", danger = false, input = null, statusOptions = null }) {
    return new Promise((resolve) => {
      const overlay = $("#modalOverlay");
      const card = $("#modalCard");
      const statusHtml = statusOptions
        ? `<select class="modal-input" id="modalStatus">
             ${statusOptions.map((o) => `<option value="${escapeHtml(o.value)}">${escapeHtml(o.label)}</option>`).join("")}
           </select>`
        : "";
      const inputHtml = input
        ? `<textarea class="modal-input" id="modalInput" rows="3" placeholder="${escapeHtml(input.placeholder || "")}"></textarea>
           <span class="modal-err" id="modalErr" hidden>${escapeHtml(input.error || "This field is required.")}</span>`
        : "";
      card.innerHTML = `
        <h3 class="modal-title">${escapeHtml(title)}</h3>
        ${body ? `<p class="modal-body">${body}</p>` : ""}
        ${statusHtml}
        ${inputHtml}
        <div class="modal-actions">
          <button class="btn btn-ghost" data-modal-cancel>Cancel</button>
          <button class="btn ${danger ? "btn-danger" : "btn-primary"}" data-modal-ok>${escapeHtml(confirmText)}</button>
        </div>`;
      overlay.hidden = false;
      requestAnimationFrame(() => overlay.classList.add("show"));
      const field = $("#modalInput");
      const statusField = $("#modalStatus");
      if (field) setTimeout(() => field.focus(), 60);

      function done(val) {
        overlay.classList.remove("show");
        setTimeout(() => { overlay.hidden = true; card.innerHTML = ""; }, 200);
        resolve(val);
      }
      $("[data-modal-cancel]", card).addEventListener("click", () => done(null));
      $("[data-modal-ok]", card).addEventListener("click", () => {
        if (input) {
          const v = field.value.trim();
          if (v.length < (input.minLength || 3)) {
            $("#modalErr").hidden = false;
            field.classList.add("invalid");
            return;
          }
          done(statusOptions ? { status: statusField.value, reason: v } : v);
        } else {
          done(true);
        }
      });
      overlay.addEventListener("click", (e) => { if (e.target === overlay) done(null); }, { once: true });
    });
  }

  /* Lightweight client-side activity buffer. Phase 2 renders this into the
     Live Activity History console; for now it records tenant-local events so
     the ticker has real data to stream. */
  const ACTIVITY_KEY = "kilalanin.activity";
  function readActivity() {
    try { return JSON.parse(localStorage.getItem(ACTIVITY_KEY) || "[]"); }
    catch (_) { return []; }
  }
  function logActivity(text, kind = "") {
    const list = readActivity();
    list.unshift({ text, kind, at: Date.now() });
    localStorage.setItem(ACTIVITY_KEY, JSON.stringify(list.slice(0, 40)));
    if (typeof renderActivity === "function") renderActivity();
  }

  function fmtDate(raw) {
    if (!raw) return "—";
    // Backend stores 'YYYY-MM-DD HH:MM:SS' (UTC). Render compact + readable.
    const iso = raw.includes("T") ? raw : raw.replace(" ", "T") + "Z";
    const d = new Date(iso);
    if (isNaN(d)) return raw;
    return d.toLocaleString(undefined, {
      day: "2-digit", month: "short", year: "numeric",
      hour: "2-digit", minute: "2-digit",
    });
  }

  /* Three-tier risk model (CLAUDE.md §3). CRITICAL is deprecated: any legacy
     value still arriving from old data or an LLM response folds into HIGH. */
  const RISK_HEX = {
    HIGH: "#C82333", MEDIUM: "#E0A800",
    LOW: "#0056B3", CLEAR: "#218838",
  };
  function normRisk(level) {
    const l = String(level || "").toUpperCase();
    return l === "CRITICAL" ? "HIGH" : l;
  }
  const STATUS_CLASS = {
    "To Be Reviewed": "st-review", Hit: "st-hit", "No Match Found": "st-nomatch",
    Clear: "st-nomatch", Cleared: "st-cleared", Escalated: "st-escalated", Blocked: "st-blocked",
  };
  const STATUS_LABEL = {
    "To Be Reviewed": "Pending Review", Cleared: "Closed False Positive",
    Blocked: "Confirmed Match", "No Match Found": "Clear",
  };

  /* Per-case OSINT state, shared by the three-check tabs + the bulk ZIP
     download. Reset each time a case deep-dive is rendered; `root` is the
     container hosting the check panels (the Case Management detail view). */
  const osint = { result: null, google: null, ai: null, googleLoading: false, aiLoading: false, root: null };

  // complete ISO-3166-1 registry, rendered alphabetically by name in the combobox
  const COUNTRIES = [
    ["AF","Afghanistan"],["AX","Åland Islands"],["AL","Albania"],["DZ","Algeria"],["AS","American Samoa"],
    ["AD","Andorra"],["AO","Angola"],["AI","Anguilla"],["AQ","Antarctica"],["AG","Antigua and Barbuda"],
    ["AR","Argentina"],["AM","Armenia"],["AW","Aruba"],["AU","Australia"],["AT","Austria"],["AZ","Azerbaijan"],
    ["BS","Bahamas"],["BH","Bahrain"],["BD","Bangladesh"],["BB","Barbados"],["BY","Belarus"],["BE","Belgium"],
    ["BZ","Belize"],["BJ","Benin"],["BM","Bermuda"],["BT","Bhutan"],["BO","Bolivia"],
    ["BQ","Bonaire, Sint Eustatius and Saba"],["BA","Bosnia and Herzegovina"],["BW","Botswana"],
    ["BV","Bouvet Island"],["BR","Brazil"],["IO","British Indian Ocean Territory"],["BN","Brunei Darussalam"],
    ["BG","Bulgaria"],["BF","Burkina Faso"],["BI","Burundi"],["CV","Cabo Verde"],["KH","Cambodia"],
    ["CM","Cameroon"],["CA","Canada"],["KY","Cayman Islands"],["CF","Central African Republic"],["TD","Chad"],
    ["CL","Chile"],["CN","China"],["CX","Christmas Island"],["CC","Cocos (Keeling) Islands"],["CO","Colombia"],
    ["KM","Comoros"],["CG","Congo"],["CD","Congo, Democratic Republic of the"],["CK","Cook Islands"],
    ["CR","Costa Rica"],["CI","Côte d'Ivoire"],["HR","Croatia"],["CU","Cuba"],["CW","Curaçao"],["CY","Cyprus"],
    ["CZ","Czechia"],["DK","Denmark"],["DJ","Djibouti"],["DM","Dominica"],["DO","Dominican Republic"],
    ["EC","Ecuador"],["EG","Egypt"],["SV","El Salvador"],["GQ","Equatorial Guinea"],["ER","Eritrea"],
    ["EE","Estonia"],["SZ","Eswatini"],["ET","Ethiopia"],["FK","Falkland Islands (Malvinas)"],
    ["FO","Faroe Islands"],["FJ","Fiji"],["FI","Finland"],["FR","France"],["GF","French Guiana"],
    ["PF","French Polynesia"],["TF","French Southern Territories"],["GA","Gabon"],["GM","Gambia"],
    ["GE","Georgia"],["DE","Germany"],["GH","Ghana"],["GI","Gibraltar"],["GR","Greece"],["GL","Greenland"],
    ["GD","Grenada"],["GP","Guadeloupe"],["GU","Guam"],["GT","Guatemala"],["GG","Guernsey"],["GN","Guinea"],
    ["GW","Guinea-Bissau"],["GY","Guyana"],["HT","Haiti"],["HM","Heard Island and McDonald Islands"],
    ["VA","Holy See"],["HN","Honduras"],["HK","Hong Kong"],["HU","Hungary"],["IS","Iceland"],["IN","India"],
    ["ID","Indonesia"],["IR","Iran"],["IQ","Iraq"],["IE","Ireland"],["IM","Isle of Man"],["IL","Israel"],
    ["IT","Italy"],["JM","Jamaica"],["JP","Japan"],["JE","Jersey"],["JO","Jordan"],["KZ","Kazakhstan"],
    ["KE","Kenya"],["KI","Kiribati"],["KP","Korea (Democratic People's Republic of)"],["KR","Korea, Republic of"],
    ["KW","Kuwait"],["KG","Kyrgyzstan"],["LA","Lao People's Democratic Republic"],["LV","Latvia"],["LB","Lebanon"],
    ["LS","Lesotho"],["LR","Liberia"],["LY","Libya"],["LI","Liechtenstein"],["LT","Lithuania"],["LU","Luxembourg"],
    ["MO","Macao"],["MG","Madagascar"],["MW","Malawi"],["MY","Malaysia"],["MV","Maldives"],["ML","Mali"],
    ["MT","Malta"],["MH","Marshall Islands"],["MQ","Martinique"],["MR","Mauritania"],["MU","Mauritius"],
    ["YT","Mayotte"],["MX","Mexico"],["FM","Micronesia (Federated States of)"],["MD","Moldova"],["MC","Monaco"],
    ["MN","Mongolia"],["ME","Montenegro"],["MS","Montserrat"],["MA","Morocco"],["MZ","Mozambique"],["MM","Myanmar"],
    ["NA","Namibia"],["NR","Nauru"],["NP","Nepal"],["NL","Netherlands"],["NC","New Caledonia"],["NZ","New Zealand"],
    ["NI","Nicaragua"],["NE","Niger"],["NG","Nigeria"],["NU","Niue"],["NF","Norfolk Island"],
    ["MK","North Macedonia"],["MP","Northern Mariana Islands"],["NO","Norway"],["OM","Oman"],["PK","Pakistan"],
    ["PW","Palau"],["PS","Palestine, State of"],["PA","Panama"],["PG","Papua New Guinea"],["PY","Paraguay"],
    ["PE","Peru"],["PH","Philippines"],["PN","Pitcairn"],["PL","Poland"],["PT","Portugal"],["PR","Puerto Rico"],
    ["QA","Qatar"],["RE","Réunion"],["RO","Romania"],["RU","Russian Federation"],["RW","Rwanda"],
    ["BL","Saint Barthélemy"],["SH","Saint Helena, Ascension and Tristan da Cunha"],["KN","Saint Kitts and Nevis"],
    ["LC","Saint Lucia"],["MF","Saint Martin (French part)"],["PM","Saint Pierre and Miquelon"],
    ["VC","Saint Vincent and the Grenadines"],["WS","Samoa"],["SM","San Marino"],["ST","Sao Tome and Principe"],
    ["SA","Saudi Arabia"],["SN","Senegal"],["RS","Serbia"],["SC","Seychelles"],["SL","Sierra Leone"],
    ["SG","Singapore"],["SX","Sint Maarten (Dutch part)"],["SK","Slovakia"],["SI","Slovenia"],
    ["SB","Solomon Islands"],["SO","Somalia"],["ZA","South Africa"],
    ["GS","South Georgia and the South Sandwich Islands"],["SS","South Sudan"],["ES","Spain"],["LK","Sri Lanka"],
    ["SD","Sudan"],["SR","Suriname"],["SJ","Svalbard and Jan Mayen"],["SE","Sweden"],["CH","Switzerland"],
    ["SY","Syrian Arab Republic"],["TW","Taiwan"],["TJ","Tajikistan"],["TZ","Tanzania"],["TH","Thailand"],
    ["TL","Timor-Leste"],["TG","Togo"],["TK","Tokelau"],["TO","Tonga"],["TT","Trinidad and Tobago"],
    ["TN","Tunisia"],["TR","Türkiye"],["TM","Turkmenistan"],["TC","Turks and Caicos Islands"],["TV","Tuvalu"],
    ["UG","Uganda"],["UA","Ukraine"],["AE","United Arab Emirates"],["GB","United Kingdom"],["US","United States"],
    ["UM","United States Minor Outlying Islands"],["UY","Uruguay"],["UZ","Uzbekistan"],["VU","Vanuatu"],
    ["VE","Venezuela"],["VN","Viet Nam"],["VG","Virgin Islands (British)"],["VI","Virgin Islands (U.S.)"],
    ["WF","Wallis and Futuna"],["EH","Western Sahara"],["YE","Yemen"],["ZM","Zambia"],["ZW","Zimbabwe"],
  ].map(([code, name]) => ({ code, name })).sort((a, b) => a.name.localeCompare(b.name));

  function flag(code) {
    return code.replace(/./g, (c) => String.fromCodePoint(0x1f1e6 + c.charCodeAt(0) - 65));
  }

  // custom accessible dropdown with an inline filter; registered by name so forms can read the chosen ISO code back out
  const comboRegistry = {};

  function mountCountry(container, name) {
    container.classList.add("combo");
    container.innerHTML = `
      <button type="button" class="combo-btn placeholder" aria-haspopup="listbox">
        <span class="combo-label">Select country</span>
      </button>
      <div class="combo-pop">
        <input type="text" class="combo-search" placeholder="Search jurisdictions…" />
        <div class="combo-list" role="listbox"></div>
      </div>`;

    const btn = $(".combo-btn", container);
    const label = $(".combo-label", container);
    const search = $(".combo-search", container);
    const list = $(".combo-list", container);
    const state = { value: "", name: "" };

    function renderList(filter = "") {
      const q = filter.trim().toLowerCase();
      const rows = COUNTRIES.filter(
        (c) => !q || c.name.toLowerCase().includes(q) || c.code.toLowerCase() === q
      );
      if (!rows.length) {
        list.innerHTML = `<div class="combo-empty">No jurisdiction found</div>`;
        return;
      }
      list.innerHTML = rows
        .map(
          (c) => `<div class="combo-opt${c.code === state.value ? " selected" : ""}" data-code="${c.code}" role="option">
            <span>${flag(c.code)}</span><span>${escapeHtml(c.name)}</span></div>`
        )
        .join("");
    }

    function open() {
      container.classList.add("open");
      search.value = "";
      renderList();
      setTimeout(() => search.focus(), 10);
    }
    function close() {
      container.classList.remove("open");
    }
    function select(code, cname) {
      state.value = code;
      state.name = cname;
      label.textContent = code ? `${flag(code)}  ${cname}` : "Select country";
      btn.classList.toggle("placeholder", !code);
      close();
    }

    btn.addEventListener("click", () =>
      container.classList.contains("open") ? close() : open()
    );
    search.addEventListener("input", () => renderList(search.value));
    search.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        const first = $(".combo-opt", list);
        if (first) select(first.dataset.code, first.querySelectorAll("span")[1].textContent);
      } else if (e.key === "Escape") {
        close();
      }
    });
    list.addEventListener("click", (e) => {
      const opt = e.target.closest(".combo-opt");
      if (opt) select(opt.dataset.code, opt.querySelectorAll("span")[1].textContent);
    });
    document.addEventListener("click", (e) => {
      if (!container.contains(e.target)) close();
    });

    comboRegistry[name] = {
      get value() { return state.value; },
      reset: () => select("", ""),
    };
  }

  // calendar with month + year quick-jump dropdowns and future dates blocked
  const dobRegistry = {};
  const MONTHS = ["January","February","March","April","May","June","July","August","September","October","November","December"];

  function mountDob(container, name) {
    container.classList.add("dob");
    const today = new Date();
    const maxYear = today.getFullYear();
    let view = new Date(2000, 0, 1); // sensible default view
    let selected = null;

    container.innerHTML = `
      <div class="dob-input">
        <input type="text" class="input" readonly placeholder="Select date of birth" style="cursor:pointer" />
        <svg viewBox="0 0 20 20" fill="none"><rect x="3" y="4" width="14" height="13" rx="2" stroke="currentColor" stroke-width="1.5"/><path d="M3 8h14M7 2.5v3M13 2.5v3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>
      </div>
      <div class="cal">
        <div class="cal-head">
          <button type="button" class="cal-nav" data-prev>&lsaquo;</button>
          <select class="cal-month"></select>
          <select class="cal-year"></select>
          <button type="button" class="cal-nav" data-next>&rsaquo;</button>
        </div>
        <div class="cal-dow"><span>Su</span><span>Mo</span><span>Tu</span><span>We</span><span>Th</span><span>Fr</span><span>Sa</span></div>
        <div class="cal-grid"></div>
        <div class="cal-foot">
          <button type="button" data-clear-dob>Clear</button>
          <button type="button" data-today-dob>Today</button>
        </div>
      </div>`;

    const input = $(".input", container);
    const cal = $(".cal", container);
    const monthSel = $(".cal-month", container);
    const yearSel = $(".cal-year", container);
    const grid = $(".cal-grid", container);
    const prevBtn = $("[data-prev]", container);
    const nextBtn = $("[data-next]", container);

    monthSel.innerHTML = MONTHS.map((m, i) => `<option value="${i}">${m}</option>`).join("");
    // Year jump: current year back to 1920 — no 26+ back-arrow clicks.
    let years = "";
    for (let y = maxYear; y >= 1920; y--) years += `<option value="${y}">${y}</option>`;
    yearSel.innerHTML = years;

    function isFuture(y, m, d) {
      const dt = new Date(y, m, d);
      const t = new Date(today.getFullYear(), today.getMonth(), today.getDate());
      return dt > t;
    }

    function draw() {
      monthSel.value = view.getMonth();
      yearSel.value = view.getFullYear();
      // Block navigating past the current month.
      nextBtn.disabled =
        view.getFullYear() >= maxYear && view.getMonth() >= today.getMonth();

      const y = view.getFullYear();
      const m = view.getMonth();
      const firstDow = new Date(y, m, 1).getDay();
      const days = new Date(y, m + 1, 0).getDate();
      let cells = "";
      for (let i = 0; i < firstDow; i++) cells += `<button type="button" class="cal-day empty"></button>`;
      for (let d = 1; d <= days; d++) {
        const future = isFuture(y, m, d);
        const sel =
          selected &&
          selected.getFullYear() === y &&
          selected.getMonth() === m &&
          selected.getDate() === d;
        cells += `<button type="button" class="cal-day${sel ? " selected" : ""}" data-day="${d}"${future ? " disabled" : ""}>${d}</button>`;
      }
      grid.innerHTML = cells;
    }

    function commit() {
      if (!selected) {
        input.value = "";
      } else {
        input.value = selected.toLocaleDateString(undefined, {
          day: "2-digit", month: "short", year: "numeric",
        });
      }
    }

    input.addEventListener("click", () => {
      container.classList.toggle("open");
      if (container.classList.contains("open")) draw();
    });
    monthSel.addEventListener("change", () => { view.setMonth(+monthSel.value); draw(); });
    yearSel.addEventListener("change", () => { view.setFullYear(+yearSel.value); draw(); });
    prevBtn.addEventListener("click", () => { view.setMonth(view.getMonth() - 1); draw(); });
    nextBtn.addEventListener("click", () => { view.setMonth(view.getMonth() + 1); draw(); });
    grid.addEventListener("click", (e) => {
      const b = e.target.closest(".cal-day[data-day]");
      if (!b || b.disabled) return;
      selected = new Date(view.getFullYear(), view.getMonth(), +b.dataset.day);
      commit();
      container.classList.remove("open");
    });
    $("[data-clear-dob]", container).addEventListener("click", () => {
      selected = null; commit(); container.classList.remove("open");
    });
    $("[data-today-dob]", container).addEventListener("click", () => {
      selected = new Date(today.getFullYear(), today.getMonth(), today.getDate());
      view = new Date(selected); commit(); draw(); container.classList.remove("open");
    });
    document.addEventListener("click", (e) => {
      if (!container.contains(e.target)) container.classList.remove("open");
    });

    dobRegistry[name] = {
      get value() {
        if (!selected) return { day: null, month: null, year: null };
        return {
          day: String(selected.getDate()),
          month: String(selected.getMonth() + 1),
          year: String(selected.getFullYear()),
        };
      },
      reset() { selected = null; view = new Date(2000, 0, 1); commit(); },
    };
  }

  // Watchlist tags · Match Mode · Monitoring
  const MON_DEFAULT_KEY = "kilalanin.monitoring.default";
  function monitoringDefault() {
    return localStorage.getItem(MON_DEFAULT_KEY) === "1";
  }
  function setMonitoringDefault(on) {
    localStorage.setItem(MON_DEFAULT_KEY, on ? "1" : "0");
    $$("[data-mon-default]").forEach((cb) => { cb.checked = on; });
  }

  function initConfigControls(root) {
    $$("[data-watchlist]", root).forEach((wrap) => {
      wrap.addEventListener("click", (e) => {
        const tag = e.target.closest(".tag");
        if (tag) tag.classList.toggle("on");
      });
    });
    // Match Mode toggle (Exact / Fuzzy) — replaces the old percentage slider.
    $$("[data-mode]", root).forEach((wrap) => {
      wrap.addEventListener("click", (e) => {
        const opt = e.target.closest(".mode-opt");
        if (!opt) return;
        $$(".mode-opt", wrap).forEach((o) => o.classList.toggle("active", o === opt));
      });
    });
    // Continuous Monitoring — a single workspace-wide default mirrored on every panel.
    $$("[data-mon-default]", root).forEach((cb) => {
      cb.checked = monitoringDefault();
      cb.addEventListener("change", () => {
        setMonitoringDefault(cb.checked);
        toast(cb.checked ? "Continuous monitoring enabled for new screenings." : "Continuous monitoring turned off.",
              cb.checked ? "ok" : "");
      });
    });
  }

  function activeSources(form) {
    return $$("[data-watchlist] .tag.on", form).map((t) => t.dataset.src);
  }
  function matchMode(form) {
    const opt = $(".mode-opt.active", form);
    return (opt && opt.dataset.modeVal) || "fuzzy";
  }

  // Navigation / router
  const VIEW_META = {
    workspace: ["Screening Tool", "Run a new sanctions, PEP & adverse-media check"],
    cases: ["Case Management", "Audit ledger of all historical screenings"],
    analytics: ["Dashboard", "Metrics, alerts, client register and live activity"],
    admin: ["Admin Terminal", "Approve coworkers and manage company access"],
  };

  function switchView(view, opts = {}) {
    $$(".nav-item").forEach((n) => n.classList.toggle("active", n.dataset.view === view && !n.dataset.filter));
    $$(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + view));
    const [title, sub] = VIEW_META[view] || VIEW_META.workspace;
    $("#viewTitle").textContent = title;
    $("#viewSub").textContent = sub;
    closeSidebar();
    if (view === "cases") loadCases(opts.filter);
    if (view === "analytics") loadAnalytics();
    if (view === "admin") loadAdmin();
  }

  function initNav() {
    $$(".nav-item").forEach((item) => {
      item.addEventListener("click", () => {
        const view = item.dataset.view;
        if (item.dataset.filter) {
          switchView(view, { filter: { status: item.dataset.filter } });
        } else {
          switchView(view);
        }
      });
    });
    $("#newScreenBtn").addEventListener("click", () => {
      switchView("workspace");
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    $("#refreshBtn").addEventListener("click", () => {
      const active = $(".view.active").id.replace("view-", "");
      if (active === "cases") loadCases();
      else if (active === "analytics") loadAnalytics();
      else refreshCaseCount();
      toast("Refreshed.", "ok");
    });
  }

  // Sidebar + theme
  function openSidebar() {
    $("#sidebar").classList.add("open");
    $("#sidebarOverlay").classList.add("active");
  }
  function closeSidebar() {
    $("#sidebar").classList.remove("open");
    $("#sidebarOverlay").classList.remove("active");
  }
  function initShell() {
    $("#hamburger").addEventListener("click", openSidebar);
    $("#sidebarClose").addEventListener("click", closeSidebar);
    $("#sidebarOverlay").addEventListener("click", closeSidebar);

    const saved = localStorage.getItem("kilalanin.theme") || "light";
    document.documentElement.setAttribute("data-theme", saved);
    $("#themeToggle").addEventListener("click", () => {
      const next =
        document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      localStorage.setItem("kilalanin.theme", next);
    });

    // Personalise from the stored session, if any.
    const user = API && API.getUser && API.getUser();
    if (user && user.name) {
      $("#userName").textContent = user.name;
      if (user.role) {
        $("#userRole").textContent = user.company_name
          ? `${user.role} · ${user.company_name}`
          : user.role;
      }
      const initials = user.name.split(/\s+/).map((p) => p[0]).slice(0, 2).join("").toUpperCase();
      if (initials) $("#avatar").textContent = initials;
    }
    if (API && API.isDemoUnlimited && API.isDemoUnlimited()) {
      $("#unlimitedBadge").hidden = false;
    }

    $("#logoutBtn").addEventListener("click", async () => {
      // awaited so navigating away doesn't cancel a demo session's workspace-destroying logout request in flight
      if (API && API.logout) await API.logout();
      // .replace (not .href): drops this page from history so back can't return to a bfcache snapshot of the authenticated shell
      window.location.replace("../login_signup_page/login_signup.html");
    });
  }

  // Workspace: tabs
  function initTabs() {
    $$(".tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        const target = tab.dataset.screen;
        $$(".tab").forEach((t) => t.classList.toggle("active", t === tab));
        $$(".screen-panel").forEach((p) => {
          const on = p.id === "form-" + target;
          p.hidden = !on;
          p.classList.toggle("active", on);
        });
        $("#wsCrumb").textContent = tab.textContent.trim();
        $("#results").innerHTML = "";
      });
    });
  }

  // Field validation helpers
  function markInvalid(input) {
    input.closest("[data-field]").classList.add("invalid");
  }
  function clearInvalid(input) {
    const f = input.closest("[data-field]");
    if (f) f.classList.remove("invalid");
  }
  function initLiveClear() {
    $$("[data-field] .input").forEach((inp) => {
      inp.addEventListener("input", () => {
        if (inp.value.trim()) clearInvalid(inp);
      });
    });
  }

  // Results rendering

  /* Consolidated loading indicator (#2). A single cycling status line beside a
     thin linear progress bar — the multi-line retro terminal is retired.

     Two modes:
       * cosmetic  — cycles HUD_STAGES on a timer (synchronous requests, where
                     the server reports nothing until it answers);
       * live      — hudReport() drives it from real task progress polled off
                     GET /api/v1/tasks/{id}. The timer is stopped on the first
                     live report, so the line shows what the engine is ACTUALLY
                     doing (and a real % bar) rather than a scripted animation. */
  const HUD_STAGES = [
    "Initializing local neural net (Llama 3.1)…",
    "Parsing 10-tier global database schemas…",
    "Analyzing phonetic variants and fuzzy match scores…",
    "Evaluating homonym risks & corroborating missing DOBs…",
    "Sweeping open-source & adverse-media signals…",
    "Drafting localized executive intelligence dossier…",
  ];
  let _hudTimer = null;

  function renderLoading() {
    $("#results").innerHTML = `
      <div class="res-card slim-loader" role="status" aria-live="polite">
        <div class="slim-loader-line">
          <span class="slim-loader-dot" aria-hidden="true"></span>
          <span class="slim-loader-brand">Screening</span>
          <span class="slim-loader-text" id="hudNow">${HUD_STAGES[0]}</span>
        </div>
        <div class="hud-progress"><span></span></div>
        <div class="hud-stream" id="hudStream" hidden></div>
      </div>`;
    $("#results").scrollIntoView({ behavior: "smooth", block: "start" });

    if (_hudTimer) clearInterval(_hudTimer);
    let i = 0;
    const now = $("#hudNow");
    _hudTimer = setInterval(() => {
      i = (i + 1) % HUD_STAGES.length;
      if (now) {
        now.classList.remove("cycle");
        void now.offsetWidth; // restart the fade-in transition
        now.classList.add("cycle");
        now.textContent = HUD_STAGES[i];
      }
    }, 1400);
  }

  function stopLoadingHud() {
    if (_hudTimer) { clearInterval(_hudTimer); _hudTimer = null; }
  }

  /* Push a real, server-reported stage into the status line.
     Takes over from the cosmetic timer the first time it's called, so the line
     never interleaves invented stages with genuine ones. */
  function hudReport(detail, percent, partial) {
    const now = $("#hudNow");
    if (!now) return; // loader not on screen (e.g. batch panel) — nothing to drive
    stopLoadingHud();
    // server stages carry emoji prefixes from the terminal era — strip them for a clean single-line indicator
    const text = String(detail || "").replace(/^[^\p{L}\p{N}]+/u, "").trim();
    if (text) now.textContent = text;
    const bar = document.querySelector(".hud-progress > span");
    if (bar && typeof percent === "number" && percent > 0) {
      bar.style.animation = "none";
      bar.style.width = Math.max(2, Math.min(100, percent)) + "%";
    }
    // the local LLM's tokens stream in via `partial` while a narrative is drafted; an empty string closes the pane
    const stream = $("#hudStream");
    if (stream && typeof partial === "string") {
      if (partial) {
        stream.hidden = false;
        stream.textContent = partial;
        stream.scrollTop = stream.scrollHeight;
      } else {
        stream.hidden = true;
        stream.textContent = "";
      }
    }
  }

  function renderError(err) {
    stopLoadingHud();
    const msg =
      err && err.status === 401
        ? "Your session has expired. Please log in again."
        : (err && err.message) || "Screening failed. Please try again.";
    $("#results").innerHTML = `<div class="res-card"><div class="cleared" style="background:var(--danger-soft);border-color:var(--danger)">
        <svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2"/><path d="M12 7v6M12 16v.1" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
        <div><h3 style="color:var(--danger-soft-text)">Screening failed</h3><p style="color:var(--danger-soft-text)">${escapeHtml(msg)}</p></div>
      </div></div>`;
  }

  /** Token highlights: green for identifiers confirmed on the match, amber for
   *  missing/unverified identifiers (homonym risk). */
  function tokenRow(match) {
    const matched = (match.matched_identifiers || []).map(
      (id) => `<span class="token match">
        <svg viewBox="0 0 20 20" fill="none"><path d="M4 10.5 8 14l8-9" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>
        ${escapeHtml(String(id).replace(/_/g, " "))}</span>`
    );
    const missing = (match.missing_identifiers || []).map(
      (id) => `<span class="token missing">
        <svg viewBox="0 0 20 20" fill="none"><path d="M10 3.5 2.5 16.5h15L10 3.5Z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M10 8v3M10 13.4v.1" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
        ${escapeHtml(String(id).replace(/_/g, " "))}</span>`
    );
    if (!matched.length && !missing.length) return "";
    return `<div class="tokens">${matched.join("")}${missing.join("")}</div>`;
  }

  /** Transparency block: the watchlist record's own identifiers + list origin +
   *  a direct link to the source profile, so it's clear WHY a name matched. */
  function matchMetaRow(m) {
    const chips = [];
    const chip = (label, val) =>
      val ? `<span class="meta-chip"><em>${label}</em>${escapeHtml(String(val))}</span>` : "";
    chips.push(chip("List origin", m.source));
    chips.push(chip("Program", m.program));
    chips.push(chip("Birthdate", m.cand_date_of_birth));
    chips.push(chip("Passport", m.cand_passport_no));
    chips.push(chip("National ID", m.cand_national_id));
    chips.push(chip("Country", m.cand_nationality));
    chips.push(chip("Listing ref", m.listing_ref));
    const link = m.source_url
      ? `<a class="source-link" href="${escapeHtml(m.source_url)}" target="_blank" rel="noopener noreferrer">
           View sanction profile
           <svg viewBox="0 0 20 20" fill="none"><path d="M7 4h9v9M16 4l-9 9M9 4H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1v-4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
         </a>`
      : "";
    const body = chips.filter(Boolean).join("");
    if (!body && !link) return "";
    return `<div class="match-meta">${body}${link}</div>`;
  }

  // Quick Summary Bar (#2): immediate at-a-glance verdict
  function summaryBar(result) {
    const hasHits = result.hit_count > 0;
    const why = hasHits
      ? escapeHtml(result.rationale || `${result.hit_count} candidate match(es) at ${result.top_match_percent || 0}% top confidence.`)
      : `No candidate matched in ${result.match_mode === "exact" ? "Exact" : "Fuzzy"} mode — subject is Clear.`;
    return `
      <div class="summary-bar risk-border-${result.risk_level}">
        <div class="sum-metric">
          <span class="sum-num">${result.hit_count}</span>
          <span class="sum-lab">Total Matches</span>
        </div>
        <div class="sum-metric">
          <span class="badge lg risk-${result.risk_level}">${result.risk_level}</span>
          <span class="sum-lab">Composite Risk · ${result.risk_score}/100</span>
        </div>
        <div class="sum-why"><span class="sum-why-lab">Why</span>${why}
          ${result.escalate ? '<span class="escalate-flag">Escalation recommended</span>' : ""}</div>
      </div>`;
  }

  // Compact accordion match row (#1)
  const DIRECT_CUTOFF = 95; // >= 95% match% => "Direct Name Match", else Fuzzy
  function compactRow(m, idx) {
    const tier = m.source_list_code
      ? `<span class="tier-badge">${escapeHtml(m.source_list_code)}</span>`
      : `<span class="chip">${escapeHtml(m.category)}</span>`;
    const detail = `${tokenRow(m)}${matchMetaRow(m)}${m.narrative ? `<p class="hit-narr">${escapeHtml(m.narrative)}</p>` : ""}`;
    return `
      <div class="mrow" data-entity="${escapeHtml(m.entity_id || "")}" data-idx="${idx}">
        <label class="mrow-check"><input type="checkbox" /></label>
        <div class="mrow-main" data-expand>
          <div class="mrow-name">${escapeHtml(m.matched_name)}
            <span class="mrow-pct risk-${m.match_percent >= DIRECT_CUTOFF ? "HIGH" : "MEDIUM"}">${m.match_percent}%</span></div>
          <div class="mrow-sub">${tier} ${escapeHtml(m.source)}${m.program ? " · " + escapeHtml(m.program) : ""}</div>
        </div>
        <button type="button" class="mrow-toggle" data-expand aria-label="Toggle details">
          <svg viewBox="0 0 20 20" fill="none"><path d="M6 8l4 4 4-4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </button>
        ${detail ? `<div class="mrow-detail" hidden>${detail}</div>` : ""}
      </div>`;
  }

  function matchGroup(title, sub, matches, openDefault) {
    if (!matches.length) return "";
    const rows = matches.map((m) => compactRow(m, m._idx)).join("");
    return `
      <div class="mgroup${openDefault ? " open" : ""}">
        <button type="button" class="mgroup-head" data-acc>
          <svg class="mgroup-chev" viewBox="0 0 20 20" fill="none"><path d="M7 5l5 5-5 5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>
          <span class="mgroup-title">${title}</span>
          <span class="mgroup-sub">${sub}</span>
          <span class="mgroup-count">${matches.length}</span>
        </button>
        <div class="mgroup-body">${rows}</div>
      </div>`;
  }

  /* Full interactive match list (accordion rows + bulk toolbar). Lives on the
     Case Management deep-dive (#3); the workspace only shows the summary. */
  function matchesPanel(rawMatches) {
    const matches = (rawMatches || []).map((m, i) => ({ ...m, _idx: i }));
    if (!matches.length) return "";
    const direct = matches.filter((m) => m.match_percent >= DIRECT_CUTOFF);
    const fuzzy = matches.filter((m) => m.match_percent < DIRECT_CUTOFF);
    return `<div class="matches-panel">
        <div class="matches-toolbar">
          <span class="matches-title">${matches.length} potential match${matches.length === 1 ? "" : "es"}</span>
          <div class="matches-tools">
            <button class="btn btn-sm" data-select-all>Select All</button>
            <button class="btn btn-sm btn-primary" data-disp-open>Record Disposition</button>
          </div>
        </div>
        ${matchGroup("Direct Name Matches", "Exact / high-confidence", direct, true)}
        ${matchGroup("Similar / Fuzzy Matches", "Phonetic · transliteration · lower score", fuzzy, direct.length === 0)}
      </div>`;
  }

  /* Degraded third-party feeds (e.g. a sanctions list API down): note it
     without blocking the result — screening ran on the last good snapshot. */
  function sourceHealthNote(list) {
    if (!list || !list.length) return "";
    return `<div class="src-warn">
        <svg viewBox="0 0 20 20" fill="none"><path d="M10 3.5 2.5 16.5h15L10 3.5Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M10 8v3M10 13.4v.1" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>
        <span><strong>${escapeHtml(list.join(", "))}</strong> currently unavailable —
        screening used the last good local snapshot of ${list.length === 1 ? "this list" : "these lists"}.</span>
      </div>`;
  }

  /* Workspace result (#3, Step 1): a high-level verdict only. The interactive
     match list, checkboxes and Close buttons live in Case Management. */
  function renderResults(result) {
    stopLoadingHud();
    result.risk_level = normRisk(result.risk_level);
    const hasHits = result.hit_count > 0;
    const matches = result.matches || [];
    const directCount = matches.filter((m) => m.match_percent >= DIRECT_CUTOFF).length;
    const fuzzyCount = matches.length - directCount;

    const outcome = hasHits
      ? `<div class="ws-outcome">
           <div class="ws-outcome-text">
             <h3>${matches.length} Potential Match${matches.length === 1 ? "" : "es"} Found</h3>
             <p>${directCount} Direct · ${fuzzyCount} Fuzzy — open the case to review, verify and disposition each match.</p>
           </div>
           <button class="btn btn-primary" data-open-case>
             Investigate Case
             <svg viewBox="0 0 20 20" fill="none"><path d="M4 10h11M11 5.5 15.5 10 11 14.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
           </button>
         </div>`
      : `<div class="cleared">
           <svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2"/><path d="M8 12.5 11 15.5 16.5 9" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
           <div>
             <h3>Clear: Standard onboarding may proceed.</h3>
             <p>No matches returned in ${result.match_mode === "exact" ? "Exact" : "Fuzzy"} match mode — the case is Clear and no compliance disposition is required.</p>
           </div>
         </div>`;

    $("#results").innerHTML = `
      ${summaryBar(result)}
      <div class="res-card">
        <div class="res-meta-line">Case <strong>${escapeHtml(result.case_id)}</strong> ·
          ${result.match_mode === "exact" ? "Exact" : "Fuzzy"} match ·
          status <strong>${escapeHtml(STATUS_LABEL[result.status] || result.status)}</strong></div>
        ${sourceHealthNote(result.unavailable_sources)}
        ${outcome}
      </div>`;

    $("#results").scrollIntoView({ behavior: "smooth", block: "start" });
    const open = $("[data-open-case]", $("#results"));
    if (open) open.addEventListener("click", () => {
      switchView("cases");
      openCase(result.case_id);
    });
    refreshCaseCount();
    logActivity(
      result.hit_count > 0
        ? `Analyst ${currentUserName()} executed manual screening on ${result.subject_name} (${result.top_match_percent || 0}% match)`
        : `Analyst ${currentUserName()} screened ${result.subject_name} — no match`
    );
    loadActivity();
  }

  /* ── Three-check tabs: Kilalanin · Google Search · AI Search ──
     Mounted on the Case Management deep-dive; `osint.root` remembers which
     container hosts the panels so the loaders render into the right place. */
  function wireCheckTabs(result, root) {
    osint.root = root;
    $$(".check-tab", root).forEach((tab) =>
      tab.addEventListener("click", () => {
        const which = tab.dataset.check;
        $$(".check-tab", root).forEach((t) => t.classList.toggle("active", t === tab));
        $$(".check-panel", root).forEach((p) => { p.hidden = p.dataset.panel !== which; p.classList.toggle("active", p.dataset.panel === which); });
        if (which === "google") loadGoogleTab(result);
        if (which === "ai") loadAiTab(result);
      })
    );
    const dl = $("[data-download-all]", root);
    if (dl) dl.addEventListener("click", () => downloadAllReports(result, dl));
  }

  function tabPanel(which) {
    const root = osint.root || $("#results");
    return $(`.check-panel[data-panel="${which}"]`, root);
  }

  function panelLoading(label) {
    return `<div class="panel-loading"><span class="spinner"></span> ${escapeHtml(label)}</div>`;
  }

  /* -- Google Search tab (checkbox batch-closing, mirrors the core match workflow) -- */
  const GOOGLE_STATUS_LABEL = {
    FALSE_POSITIVE: "False Positive", TRUE_MATCH: "Confirmed True Match", PARTIAL_MATCH: "Partial Match",
  };

  async function loadGoogleTab(result, force = false) {
    if (osint.googleLoading) return;
    if (osint.google && !force) return; // already loaded
    const panel = tabPanel("google");
    if (!panel) return;
    osint.googleLoading = true;
    panel.innerHTML = panelLoading("Querying open-source web results for " + result.subject_name + "…");
    try {
      const [data, dispositions] = await Promise.all([
        API.googleSearch(result.subject_name, result.case_id, 8),
        API.getGoogleDispositions(result.case_id).catch(() => ({ items: [] })),
      ]);
      // Merge persisted closures (keyed by result URL) so a reopened case shows prior resolutions.
      const byUrl = new Map();
      (dispositions.items || []).forEach((d) => byUrl.set(d.result_url, d));
      data.results = (data.results || []).map((r) => {
        const d = byUrl.get(r.url);
        return d ? { ...r, closed: true, disposition: d.disposition, justification: d.justification } : r;
      });
      osint.google = data;
      renderGooglePanel();
    } catch (e) {
      panel.innerHTML = `<div class="panel-error">Google Search unavailable: ${escapeHtml(e.message)}
        <button class="btn btn-sm" data-retry-google>Retry</button></div>`;
      const r = $("[data-retry-google]", panel);
      if (r) r.addEventListener("click", () => { osint.google = null; loadGoogleTab(result, true); });
    } finally {
      osint.googleLoading = false;
    }
  }

  function renderGooglePanel() {
    const panel = tabPanel("google");
    if (!panel || !osint.google) return;
    const results = osint.google.results || [];
    const live = osint.google.live;
    const rows = results.map((r, i) => `
      <div class="gs-row${r.closed ? " closed" : ""}" data-gs="${i}">
        <label class="gs-check"><input type="checkbox" data-gs-check="${i}" ${r.closed ? "disabled" : ""}/></label>
        <div class="gs-main">
          <a class="gs-title" href="${escapeHtml(r.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(r.title)}</a>
          <div class="gs-domain">${escapeHtml(r.domain || r.source || "")}${r.published ? " · " + escapeHtml(String(r.published).slice(0, 16)) : ""}</div>
          <div class="gs-snippet">${escapeHtml(r.snippet || "")}</div>
          ${r.closed ? `<div class="gs-resolution gs-resolution-${escapeHtml(String(r.disposition || "").toLowerCase().replace(/_/g, "-"))}">${escapeHtml(GOOGLE_STATUS_LABEL[r.disposition] || r.disposition || "")}</div>
            <div class="gs-reason">${escapeHtml(r.justification || "")}</div>` : ""}
        </div>
      </div>`).join("");
    panel.innerHTML = `
      <div class="gs-head">
        <div>${results.length} result${results.length === 1 ? "" : "s"} for <strong>${escapeHtml(osint.google.query)}</strong></div>
        <span class="gs-src ${live ? "live" : "mock"}">${live ? "Live · Google News" : "Offline sample data"}</span>
      </div>
      <div class="gs-toolbar">
        <button class="btn btn-sm" data-gs-select-all>Select All</button>
        <button class="btn btn-sm" data-gs-close-selected disabled>Close Selected</button>
        <button class="btn btn-sm btn-ok" data-gs-close-all>Close All</button>
      </div>
      <div class="gs-list">${rows || '<div class="panel-empty">No open-source results found.</div>'}</div>`;
    const selAllBtn = $("[data-gs-select-all]", panel);
    const syncSel = () => {
      const n = $$("[data-gs-check]:checked", panel).length;
      const selBtn = $("[data-gs-close-selected]", panel);
      if (selBtn) { selBtn.disabled = n === 0; selBtn.textContent = n ? `Close Selected (${n})` : "Close Selected"; }
      if (selAllBtn) {
        const boxes = $$("[data-gs-check]:not(:disabled)", panel);
        const allChecked = boxes.length > 0 && boxes.every((cb) => cb.checked);
        selAllBtn.textContent = allChecked ? "Deselect All" : "Select All";
      }
    };
    $$("[data-gs-check]", panel).forEach((cb) => cb.addEventListener("change", syncSel));
    if (selAllBtn) selAllBtn.addEventListener("click", () => {
      const boxes = $$("[data-gs-check]:not(:disabled)", panel);
      const allChecked = boxes.length > 0 && boxes.every((cb) => cb.checked);
      boxes.forEach((cb) => { cb.checked = !allChecked; });
      syncSel();
    });
    const selBtn = $("[data-gs-close-selected]", panel);
    if (selBtn) selBtn.addEventListener("click", () => {
      const rows = $$(".gs-row", panel).filter((row) => $("[data-gs-check]", row).checked);
      closeGoogleResults(rows);
    });
    const allBtn = $("[data-gs-close-all]", panel);
    if (allBtn) allBtn.addEventListener("click", () => {
      const rows = $$(".gs-row", panel).filter((row) => !row.classList.contains("closed"));
      closeGoogleResults(rows);
    });
  }

  /* Batch-close Google/open-source results: mandatory resolution status + reason,
     persisted per result (advisory only — never touches case status, see workflow.py). */
  async function closeGoogleResults(rows) {
    const result = osint.result;
    if (!result || !rows.length) return;
    const n = rows.length;
    const choice = await openModal({
      title: `Close ${n} Google result${n === 1 ? "" : "s"}`,
      body: "Select a resolution status and record a mandatory reason. This is written to the tamper-evident audit ledger.",
      confirmText: n === 1 ? "Close Result" : "Close Results",
      statusOptions: [
        { value: "FALSE_POSITIVE", label: "False Positive" },
        { value: "TRUE_MATCH", label: "Confirmed True Match" },
        { value: "PARTIAL_MATCH", label: "Partial Match" },
      ],
      input: { placeholder: "Reason for closing (required)…", minLength: 3,
               error: "A reason is required to close results." },
    });
    if (!choice) return;
    try {
      for (const row of rows) {
        const idx = +row.dataset.gs;
        const r = osint.google.results[idx];
        await API.setGoogleDisposition(result.case_id, choice.status, choice.reason, r.url, r.title);
        r.closed = true; r.disposition = choice.status; r.justification = choice.reason;
      }
      renderGooglePanel();
      toast(n === 1 ? "Result closed." : `${n} results closed.`, "ok");
      logActivity(`Case ${result.case_id} — ${n} Google result(s) closed as ${GOOGLE_STATUS_LABEL[choice.status]} by ${currentUserName()}`);
    } catch (e) {
      toast(e.message, "err");
    }
  }

  /* -- AI Search tab (structured llama3.1 intelligence card) -- */
  async function loadAiTab(result, force = false) {
    if (osint.aiLoading) return;
    if (osint.ai && !force) return;
    const panel = tabPanel("ai");
    if (!panel) return;
    osint.aiLoading = true;
    panel.innerHTML = panelLoading("Generating local AI intelligence brief (Llama 3.1)…");
    try {
      // Feed the model the watchlist matches + any known adverse headlines.
      const matches = (result.matches || []).map((m) => ({
        matched_name: m.matched_name, source: m.source, category: m.category,
        score: typeof m.score === "number" ? m.score : (m.match_percent || 0) / 100,
      }));
      const articles = ((osint.google && osint.google.results) || [])
        .filter((r) => r.disposition === "TRUE_MATCH").map((r) => ({ title: r.title, source: r.domain || r.source }));
      const dossier = await API.aiSearch({
        name: result.subject_name, case_id: result.case_id,
        risk_level: result.risk_level, matches, articles,
      });
      osint.ai = dossier;
      renderAiPanel();
    } catch (e) {
      panel.innerHTML = `<div class="panel-error">AI Search unavailable: ${escapeHtml(e.message)}
        <button class="btn btn-sm" data-retry-ai>Retry</button></div>`;
      const r = $("[data-retry-ai]", panel);
      if (r) r.addEventListener("click", () => { osint.ai = null; loadAiTab(result, true); });
    } finally {
      osint.aiLoading = false;
    }
  }

  function renderAiPanel() {
    const panel = tabPanel("ai");
    if (!panel || !osint.ai) return;
    const d = osint.ai;
    const flags = (d.risk_assessment || []).map((f) => {
      const lvl = normRisk(f.level || "LOW");
      return `<div class="ai-flag risk-border-${lvl}">
        <div class="ai-flag-top"><span class="badge sm risk-${lvl}">${lvl}</span>
          <span class="ai-flag-label">${escapeHtml(f.label || "")}</span></div>
        ${f.note ? `<p class="ai-flag-note">${escapeHtml(f.note)}</p>` : ""}</div>`;
    }).join("") || '<p class="ai-muted">No specific threat flags identified.</p>';
    const assoc = (d.associations || []).map((a) => `
      <div class="ai-assoc">
        <span class="ai-assoc-type ${escapeHtml(String(a.type || "other").toLowerCase())}">${escapeHtml(String(a.type || "other"))}</span>
        <strong>${escapeHtml(a.name || "")}</strong>
        ${a.relationship ? `<span class="ai-assoc-rel">${escapeHtml(a.relationship)}</span>` : ""}
      </div>`).join("") || '<p class="ai-muted">No corporate or political associations surfaced.</p>';
    const engine = d.engine || "offline-fallback";
    const engineLabel = engine.startsWith("local") ? "Local Llama 3.1" : engine.startsWith("claude") ? "Claude" : "Local Rules Engine";
    panel.innerHTML = `
      <div class="ai-card">
        <div class="ai-card-head">
          <span class="ai-engine">${escapeHtml(engineLabel)}</span>
          <span class="ai-badge">AI Intelligence Brief</span>
        </div>
        <section class="ai-sec"><h5>Executive Summary</h5>
          <p class="ai-summary">${escapeHtml(d.executive_summary || "No summary available.")}</p></section>
        <section class="ai-sec"><h5>Localized Risk Assessment</h5>
          <div class="ai-flags">${flags}</div></section>
        <section class="ai-sec"><h5>Corporate / Political Associations</h5>
          <div class="ai-assocs">${assoc}</div></section>
        <p class="ai-disclaimer">AI-generated · advisory only. Confirm findings before any disposition.</p>
      </div>`;
  }

  // Bulk ZIP download: 4 named PDFs in one folder (JSZip + FileSaver)
  async function downloadAllReports(result, btn) {
    if (typeof JSZip === "undefined" || typeof saveAs === "undefined") {
      toast("ZIP libraries failed to load.", "err");
      return;
    }
    const orig = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Compiling…';
    try {
      // Make sure the Google + AI evidence exists so their PDFs aren't empty.
      if (!osint.google) await loadGoogleTab(result, false);
      if (!osint.ai) await loadAiTab(result, false);
      const bundle = await API.reportBundle(result.case_id, osint.google || {}, osint.ai || {});
      const zip = new JSZip();
      const folder = zip.folder(bundle.folder);
      bundle.files.forEach((f) => folder.file(f.name, f.b64, { base64: true }));
      const blob = await zip.generateAsync({ type: "blob", compression: "DEFLATE" });
      saveAs(blob, bundle.zip_name);
      toast("Downloaded " + bundle.zip_name, "ok");
      logActivity(`Analyst ${currentUserName()} downloaded the full report bundle for ${result.subject_name}`);
    } catch (e) {
      toast("Bundle download failed: " + e.message, "err");
    } finally {
      btn.disabled = false;
      btn.innerHTML = orig;
    }
  }

  /* Accordion + row expand + select-all (visual selection; closing is a case-level Record Disposition). */
  function wireMatchPanel(el) {
    $$("[data-acc]", el).forEach((head) =>
      head.addEventListener("click", () => head.closest(".mgroup").classList.toggle("open")));
    $$(".mrow [data-expand]", el).forEach((t) =>
      t.addEventListener("click", () => {
        const row = t.closest(".mrow");
        const d = $(".mrow-detail", row);
        if (d) { d.hidden = !d.hidden; row.classList.toggle("expanded", !d.hidden); }
      }));
    const selAllBtn = $("[data-select-all]", el);
    if (selAllBtn) selAllBtn.addEventListener("click", () => {
      const boxes = $$(".mrow:not(.closed) .mrow-check input", el);
      const allChecked = boxes.length > 0 && boxes.every((cb) => cb.checked);
      boxes.forEach((cb) => { cb.checked = !allChecked; });
      selAllBtn.textContent = allChecked ? "Select All" : "Deselect All";
    });
  }

  // Screening submit
  function requireApi() {
    if (!API) {
      toast("API client not loaded.", "err");
      return false;
    }
    if (!API.isAuthenticated()) {
      toast("Not signed in — please log in to run a live screening.", "err");
      return false;
    }
    return true;
  }

  function resetMatchMode(form) {
    $$(".mode-opt", form).forEach((o) => o.classList.toggle("active", o.dataset.modeVal === "fuzzy"));
  }

  /** Honour the workspace-wide Continuous Monitoring default: enrol the freshly
   *  screened subject so it is re-checked against future watchlist updates. */
  async function autoEnrolMonitoring(result) {
    if (!monitoringDefault()) return;
    try {
      await API.scheduleMonitoring({
        case_id: result.case_id, subject_name: result.subject_name,
        frequency: "weekly", threshold: result.threshold,
        entity: result.subject_type === "entity",
      });
      logActivity(`Continuous monitoring enabled for ${result.subject_name} (${result.case_id})`);
    } catch (_) { /* non-blocking — monitoring is best-effort */ }
  }

  async function submitScreen(payload, btn) {
    if (!requireApi()) return;
    const orig = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Screening…';
    renderLoading();
    try {
      // 202 + poll: the HUD tracks the real task (candidate load -> match -> dossier drafting), never a cosmetic timer
      const result = await API.screenLive(payload, {
        onProgress: (t) => hudReport(t.detail, t.percent, t.partial),
      });
      renderResults(result);
      autoEnrolMonitoring(result);
    } catch (err) {
      console.error("[screen] failed:", err);
      renderError(err);
    } finally {
      btn.disabled = false;
      btn.innerHTML = orig;
    }
  }

  function initIndividualForm() {
    const form = $("#form-individual");
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const first = $("#i_firstName");
      const last = $("#i_lastName");
      const caseId = $("#i_caseId");
      const reportId = $("#i_reportId");
      let ok = true;
      // Mandatory: cannot screen with blank target name fields.
      if (!first.value.trim()) { markInvalid(first); ok = false; }
      if (!last.value.trim()) { markInvalid(last); ok = false; }
      // Mandatory: analyst must supply a custom Case ID + Reference/Report ID.
      if (!caseId.value.trim()) { markInvalid(caseId); ok = false; }
      if (!reportId.value.trim()) { markInvalid(reportId); ok = false; }
      if (!ok) { toast("Case ID, Reference ID and subject name are all required.", "err"); return; }

      const dob = dobRegistry.i_dob.value;
      const payload = {
        client_case_id: caseId.value.trim(),
        inquiry_ref: reportId.value.trim(),
        subject_type: "individual",
        first_name: first.value.trim(),
        last_name: last.value.trim(),
        father_name: $("#i_father").value.trim() || null,
        mother_name: $("#i_mother").value.trim() || null,
        nationality: comboRegistry.i_nationality.value || null,
        country_residence: comboRegistry.i_residence.value || null,
        birth_country: comboRegistry.i_birthCountry.value || null,
        passport_no: $("#i_passport").value.trim() || null,
        date_of_birth: dob,
        watchlist_sources: activeSources(form),
        match_mode: matchMode(form),
      };
      submitScreen(payload, form.querySelector('button[type="submit"]'));
    });

    $("[data-clear]", form).addEventListener("click", () => {
      form.reset();
      $$("[data-field]", form).forEach((f) => f.classList.remove("invalid"));
      comboRegistry.i_nationality.reset();
      comboRegistry.i_residence.reset();
      comboRegistry.i_birthCountry.reset();
      dobRegistry.i_dob.reset();
      $$("[data-watchlist] .tag", form).forEach((t) => t.classList.add("on"));
      resetMatchMode(form);
      $("#results").innerHTML = "";
    });
  }

  function initCorporateForm() {
    const form = $("#form-corporate");
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const name = $("#c_name");
      const caseId = $("#c_caseId");
      const reportId = $("#c_reportId");
      let ok = true;
      if (!name.value.trim()) { markInvalid(name); ok = false; }
      if (!caseId.value.trim()) { markInvalid(caseId); ok = false; }
      if (!reportId.value.trim()) { markInvalid(reportId); ok = false; }
      if (!ok) { toast("Case ID, Reference ID and entity name are all required.", "err"); return; }
      const aliases = $("#c_aliases").value.split(",").map((s) => s.trim()).filter(Boolean);
      const payload = {
        client_case_id: caseId.value.trim(),
        inquiry_ref: reportId.value.trim(),
        subject_type: "entity",
        full_name: name.value.trim(),
        registry_code: $("#c_registry").value.trim() || null,
        country_registration: comboRegistry.c_country.value || null,
        aliases,
        strip_noise: $("#c_stripNoise").checked,
        watchlist_sources: activeSources(form),
        match_mode: matchMode(form),
      };
      submitScreen(payload, form.querySelector('button[type="submit"]'));
    });

    $("[data-clear]", form).addEventListener("click", () => {
      form.reset();
      $$("[data-field]", form).forEach((f) => f.classList.remove("invalid"));
      comboRegistry.c_country.reset();
      $$("[data-watchlist] .tag", form).forEach((t) => t.classList.add("on"));
      resetMatchMode(form);
      $("#results").innerHTML = "";
    });
  }

  /* ── CSV batch engine: dropzone, in-browser parse, live progress bar ──
     Hybrid template: shared Case ID + Reference + EntityType, then an
     Individual block and a Corporate block. Users fill only the block matching
     the EntityType and leave the other blank. */
  const TEMPLATE_HEADERS = [
    "Case ID*", "Reference / Report ID*", "EntityType* (Individual/Corporate)",
    "Full Name", "Date of Birth", "Nationality", "National ID Number", "Passport No.",
    "Entity Name", "Registry / Tax ID", "Country of Registration", "Aliases",
  ];
  // client-side mirrors of the server guardrails (config.BATCH_MAX_ROWS/BATCH_MAX_UPLOAD_BYTES) for instant feedback only — keep in step
  const BATCH_MAX_ROWS = 1000;
  const BATCH_MAX_BYTES = 10 * 1024 * 1024;
  let batchRecords = [];

  function downloadTemplate() {
    const rows = [
      TEMPLATE_HEADERS.join(","),
      // Individual — corporate columns left blank
      "CASE-2026-0001,REF-1001,Individual,Juan Dela Cruz,1980-05-12,PH,PH-482910,P1234567,,,,",
      // Corporate — individual columns left blank
      "CASE-2026-0002,REF-1002,Corporate,,,,,,Sunrise Trading Corporation,CRN-9920,SG,Sunrise Trading Co;Sunrise Corp",
      "CASE-2026-0003,REF-1003,Individual,Maria Santos,1975-11-03,PH,,,,,,",
    ].join("\r\n");
    const blob = new Blob([rows], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "template.csv";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  /** RFC-4180-ish single line splitter (handles quoted fields + escaped quotes). */
  function splitCsvLine(line) {
    const out = [];
    let cur = "", inQ = false;
    for (let i = 0; i < line.length; i++) {
      const c = line[i];
      if (inQ) {
        if (c === '"' && line[i + 1] === '"') { cur += '"'; i++; }
        else if (c === '"') inQ = false;
        else cur += c;
      } else if (c === '"') inQ = true;
      else if (c === ",") { out.push(cur); cur = ""; }
      else cur += c;
    }
    out.push(cur);
    return out.map((s) => s.trim());
  }

  function parseDob(raw) {
    if (!raw) return null;
    let m = raw.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);        // YYYY-MM-DD
    if (m) return { year: m[1], month: m[2], day: m[3] };
    m = raw.match(/^(\d{1,2})[/.](\d{1,2})[/.](\d{4})$/);       // DD/MM/YYYY
    if (m) return { day: m[1], month: m[2], year: m[3] };
    return null;
  }

  function parseCsv(text) {
    const lines = text.replace(/\r\n/g, "\n").split("\n").filter((l) => l.trim());
    if (!lines.length) return { records: [], error: "The file is empty." };
    // normalises headers so "EntityType* (Individual/Corporate)" matches "entitytype"
    const header = splitCsvLine(lines[0]).map((h) =>
      h.toLowerCase().replace(/\*/g, "").replace(/\(.*?\)/g, "").replace(/[\/_]/g, " ").replace(/\s+/g, " ").trim());
    const idx = (names) => { for (const n of names) { const i = header.indexOf(n); if (i >= 0) return i; } return null; };

    const iCase = idx(["case id", "caseid", "case"]);
    const iRef = idx(["reference report id", "reference id", "report id", "reference", "ref"]);
    const iType = idx(["entitytype", "entity type", "type"]);
    // Individual block
    const iName = idx(["full name", "name", "subject", "subject name"]);
    const iDob = idx(["date of birth", "dob", "birth date"]);
    const iNat = idx(["nationality", "citizenship"]);
    const iNid = idx(["national id number", "national id", "id number", "national id"]);
    const iPass = idx(["passport no", "passport", "passport number"]);
    // Corporate block
    const iEnt = idx(["entity name", "registered entity name", "company name"]);
    const iReg = idx(["registry tax id", "registry", "tax id", "registry tax"]);
    const iCoR = idx(["country of registration", "country registration", "country"]);
    const iAlias = idx(["aliases", "trade names", "known aliases"]);

    if (iCase == null || iRef == null || iType == null)
      return { records: [], error: "Header must include Case ID, Reference / Report ID and EntityType columns." };

    const cell = (cols, i) => (i != null ? (cols[i] || "").trim() : "");
    const records = [];
    for (let r = 1; r < lines.length; r++) {
      const cols = splitCsvLine(lines[r]);
      const rawType = cell(cols, iType).toLowerCase();
      const isCorp = rawType.startsWith("corp") || rawType.startsWith("entity");
      const subject_type = isCorp ? "entity" : "individual";
      // the name comes from the block matching EntityType; the other block is expected blank and is ignored
      const name = isCorp ? cell(cols, iEnt) : cell(cols, iName);
      const rec = {
        _row: r + 1,
        subject_type,
        client_case_id: cell(cols, iCase) || null,
        inquiry_ref: cell(cols, iRef) || null,
        full_name: name || null,
        match_mode: matchMode($("#form-batch")),
      };
      if (isCorp) {
        rec.registry_code = cell(cols, iReg) || null;
        rec.country_registration = cell(cols, iCoR) || null;
        rec.aliases = cell(cols, iAlias) ? cell(cols, iAlias).split(/[;|]/).map((s) => s.trim()).filter(Boolean) : [];
        rec.strip_noise = true;
      } else {
        rec.date_of_birth = parseDob(cell(cols, iDob));
        rec.nationality = cell(cols, iNat) || null;
        rec.national_id = cell(cols, iNid) || null;
        rec.passport_no = cell(cols, iPass) || null;
      }
      // Client-side validation for immediate feedback (backend re-validates too).
      const problems = [];
      if (!rec.client_case_id) problems.push("missing Case ID");
      if (!rec.inquiry_ref) problems.push("missing Reference / Report ID");
      if (!name) problems.push(isCorp ? "missing Entity Name" : "missing Full Name");
      rec._error = problems.length ? problems.join("; ") : null;
      records.push(rec);
    }
    if (records.length > BATCH_MAX_ROWS)
      return { records: [], error: `Too many rows (${records.length}). Limit is ${BATCH_MAX_ROWS}.` };
    return { records, error: records.length ? null : "No valid data rows found." };
  }

  function setBatchProgress(done, total, label) {
    const wrap = $("#b_progress");
    wrap.hidden = false;
    const pct = total ? Math.round((done / total) * 100) : 0;
    $("#b_progressFill").style.width = pct + "%";
    $("#b_progressPct").textContent = pct + "%";
    $("#b_progressLabel").textContent = label || `Screening ${done} of ${total}…`;
  }

  function applyParsedBatch(file, records, invalidCount) {
    batchRecords = records;
    const indiv = records.filter((r) => r.subject_type === "individual").length;
    const corp = records.length - indiv;
    $("#b_fileChip").hidden = false;
    $("#b_fileName").textContent = file.name;
    $("#b_fileMeta").textContent =
      `${records.length} row${records.length === 1 ? "" : "s"} · ${indiv} individual · ${corp} corporate` +
      (invalidCount ? ` · ${invalidCount} skipped` : "") + ` · ${(file.size / 1024).toFixed(1)} KB`;
    $("#b_run").disabled = records.length === 0;
    $("#b_dropzone").classList.add("has-file");
    toast(invalidCount
      ? `Parsed ${records.length} rows (${invalidCount} skipped for missing required fields).`
      : `Parsed ${records.length} rows from ${file.name}.`, invalidCount ? "" : "ok");
  }

  function handleFile(file) {
    if (!file) return;
    const isCsv = /\.csv$/i.test(file.name) || file.type === "text/csv";
    const isExcel = /\.xlsx?$/i.test(file.name);
    if (!isCsv && !isExcel) {
      toast("Please upload a .csv, .xlsx or .xls file.", "err");
      return;
    }
    // fail fast rather than pushing a huge body at the server just to be rejected (the server re-checks this regardless)
    if (file.size > BATCH_MAX_BYTES) {
      toast(
        `That file is ${(file.size / 1024 / 1024).toFixed(1)} MB — the limit is ` +
        `${BATCH_MAX_BYTES / 1024 / 1024} MB. Split the roster into smaller files.`,
        "err"
      );
      return;
    }
    // Excel is parsed on the backend (openpyxl / xlrd); CSV parses in-browser.
    if (isExcel) {
      if (!requireApi()) return;
      toast("Reading spreadsheet…", "");
      API.uploadBatchFile(file)
        .then((res) => {
          const recs = (res.records || []).map((r) => ({ ...r, _error: null }));
          if (!recs.length) { toast((res.errors && res.errors[0] && res.errors[0].error) || "No valid rows found.", "err"); return; }
          applyParsedBatch(file, recs, (res.errors || []).length);
        })
        .catch((e) => toast(e.message, "err"));
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const { records, error } = parseCsv(String(reader.result || ""));
      if (error) { toast(error, "err"); return; }
      applyParsedBatch(file, records, records.filter((r) => r._error).length);
    };
    reader.onerror = () => toast("Could not read the file.", "err");
    reader.readAsText(file);
  }

  function clearBatchFile() {
    batchRecords = [];
    $("#b_file").value = "";
    $("#b_fileChip").hidden = true;
    $("#b_progress").hidden = true;
    $("#b_run").disabled = true;
    $("#b_dropzone").classList.remove("has-file");
  }

  function initBatchForm() {
    const dz = $("#b_dropzone");
    const fileInput = $("#b_file");
    const runBtn = $("#b_run");

    $("#b_template").addEventListener("click", downloadTemplate);
    dz.addEventListener("click", () => fileInput.click());
    dz.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileInput.click(); }
    });
    fileInput.addEventListener("change", () => handleFile(fileInput.files[0]));
    ["dragenter", "dragover"].forEach((ev) =>
      dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("dragging"); }));
    ["dragleave", "drop"].forEach((ev) =>
      dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("dragging"); }));
    dz.addEventListener("drop", (e) => handleFile(e.dataTransfer.files[0]));
    $("#b_fileClear").addEventListener("click", clearBatchFile);

    runBtn.addEventListener("click", async () => {
      if (!requireApi()) return;
      if (!batchRecords.length) { toast("Upload a CSV file first.", "err"); return; }
      const mode = matchMode($("#form-batch"));
      const withNarr = $("#b_narratives").checked;
      const total = batchRecords.length;
      const orig = runBtn.innerHTML;
      runBtn.disabled = true;
      runBtn.innerHTML = '<span class="spinner"></span> Screening…';
      setBatchProgress(0, total, `Screening 0 of ${total}…`);

      try {
        const payload = batchRecords.map((r) => {
          const p = {
            subject_type: r.subject_type, full_name: r.full_name,
            client_case_id: r.client_case_id, inquiry_ref: r.inquiry_ref,
            match_mode: mode,
          };
          if (r.subject_type === "entity") {
            Object.assign(p, {
              registry_code: r.registry_code, country_registration: r.country_registration,
              aliases: r.aliases || [], strip_noise: r.strip_noise,
            });
          } else {
            Object.assign(p, {
              date_of_birth: r.date_of_birth, nationality: r.nationality,
              national_id: r.national_id, passport_no: r.passport_no,
            });
          }
          return p;
        });

        // submit once and poll: a synchronous per-chunk loop would time out on a big batch and crowd out other analysts' screens
        const { task_id } = await API.batchScreenAsync(payload, withNarr);
        const res = await API.awaitTask(task_id, {
          onProgress: (t) => {
            const done = Math.round(((t.percent || 0) / 100) * total);
            setBatchProgress(done, total, t.detail || `Screening ${done} of ${total}…`);
          },
        });
        setBatchProgress(total, total, "Complete");
        renderBatch(res);
        logActivity(`Analyst ${currentUserName()} ran a batch screening of ${total} subjects`);
        loadActivity();
      } catch (e) {
        setBatchProgress(0, total, "Failed");
        renderError(e);
      } finally {
        runBtn.disabled = false;
        runBtn.innerHTML = orig;
        refreshCaseCount();
      }
    });
  }

  function renderBatch(res) {
    const items = res.results || res.items || [];
    const summary = res.summary || {};
    const rows = items
      .map((r) => {
        if (r.error) {
          return `<tr class="row-error">
            <td class="mono">${escapeHtml(r.client_case_id || "—")}</td>
            <td class="subj" colspan="4">Skipped — ${escapeHtml(r.error)}</td>
            <td>—</td><td>—</td>
          </tr>`;
        }
        return `<tr>
          <td class="mono">${escapeHtml(r.case_id || "—")}</td>
          <td class="subj">${escapeHtml(r.subject_name)}</td>
          <td>${r.subject_type === "entity" ? "Corporate" : "Individual"}</td>
          <td><span class="badge risk-${normRisk(r.risk_level)}">${normRisk(r.risk_level)}</span></td>
          <td>${r.hit_count > 0 ? (r.match_percent != null ? r.match_percent + "%" : "—") : "No match"}</td>
          <td>${r.hit_count}</td>
          <td>${r.escalate ? '<span class="escalate-flag">Escalate</span>' : "—"}</td>
        </tr>`;
      })
      .join("");
    $("#results").innerHTML = `
      <div class="res-card">
        <div class="res-top"><div><div class="risk-line">
          <span class="badge lg risk-HIGH">Batch complete · ${items.length} screened</span></div>
          <div class="res-meta">${summary.escalations || 0} flagged for escalation</div></div></div>
        <div class="table-scroll"><table style="min-width:680px"><thead><tr>
          <th>Case ID</th><th>Subject</th><th>Type</th><th>Severity</th><th>Match</th><th>Hits</th><th>Flag</th>
        </tr></thead><tbody>${rows}</tbody></table></div>
      </div>`;
    $("#results").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // Case Management
  let allCases = [];
  let lastFilteredCases = [];   // rows currently shown in the ledger (for register export)
  let monByCase = {};   // screening_id -> monitoring row (for the ledger toggle)

  function skeletonRows(n) {
    return Array.from({ length: n })
      .map(() => `<tr><td colspan="9"><div class="skeleton sk-row" style="margin:0"></div></td></tr>`)
      .join("");
  }

  async function loadCases(preset) {
    showLedger(); // always return to the ledger view when (re)loading cases
    const body = $("#caseBody");
    body.innerHTML = skeletonRows(6);
    if (!requireApi()) {
      body.innerHTML = `<tr><td colspan="9"><div class="empty-state">
        <svg viewBox="0 0 24 24" fill="none"><path d="M12 3 3 8v8l9 5 9-5V8l-9-5Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>
        <p>Sign in to load the case ledger.</p></div></td></tr>`;
      return;
    }
    try {
      const [{ items }, mon] = await Promise.all([
        API.listCases(200, 0),
        API.listMonitoring().catch(() => ({ items: [] })),
      ]);
      allCases = (items || []).map((c) => ({ ...c, risk_level: normRisk(c.risk_level) }));
      monByCase = {};
      (mon.items || []).forEach((m) => { if (m.screening_id) monByCase[m.screening_id] = m; });
      if (preset) {
        if (preset.status) $("#fStatus").value = preset.status;
      }
      applyCaseFilters();
    } catch (e) {
      body.innerHTML = `<tr><td colspan="9"><div class="empty-state"><p>${escapeHtml(e.message)}</p></div></td></tr>`;
    }
  }

  function applyCaseFilters() {
    const q = $("#caseSearch").value.trim().toLowerCase();
    const risk = $("#fRisk").value;
    const type = $("#fType").value;
    const status = $("#fStatus").value;

    const rows = allCases.filter((c) => {
      if (risk && c.risk_level !== risk) return false;
      if (type && c.subject_type !== type) return false;
      if (status && c.status !== status) return false;
      if (q) {
        const hay = (c.subject_name + " " + (c.inquiry_ref || "") + " " +
          (c.client_case_id || "")).toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    lastFilteredCases = rows;
    renderCaseRows(rows);
    $("#caseFootCount").textContent =
      `Showing ${rows.length} of ${allCases.length} case${allCases.length === 1 ? "" : "s"}`;
  }

  /* Download the currently-filtered ledger as a Client Register CSV. Lives in
     Case Management (not the Dashboard); the filter bar above is the pre-export
     filter (search / risk / type / status). */
  function exportCaseRegister() {
    const rows = lastFilteredCases;
    if (!rows.length) { toast("No profiles to export with the current filters.", "err"); return; }
    const headers = ["Case ID", "Reference / Report ID", "Subject",
      "Type", "Match %", "Risk Severity", "Status", "Date", "Analyst"];
    const esc = (v) => {
      const s = v == null ? "" : String(v);
      return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
    };
    const lines = [headers.join(",")];
    rows.forEach((c) => lines.push([
      c.client_case_id || "", c.inquiry_ref || "", c.subject_name,
      c.subject_type === "entity" ? "Corporate" : "Individual",
      c.hit_count > 0 && c.match_percent != null ? c.match_percent : "",
      c.risk_level, STATUS_LABEL[c.status] || c.status, c.created_at || "", c.owner || "",
    ].map(esc).join(",")));
    const blob = new Blob([lines.join("\r\n")], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `client-register-${new Date().toISOString().slice(0, 10)}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    toast(`Exported ${rows.length} profile${rows.length === 1 ? "" : "s"} to CSV.`, "ok");
  }

  function renderCaseRows(rows) {
    const body = $("#caseBody");
    if (!rows.length) {
      body.innerHTML = `<tr><td colspan="9"><div class="empty-state">
        <svg viewBox="0 0 24 24" fill="none"><circle cx="11" cy="11" r="7" stroke="currentColor" stroke-width="1.6"/><path d="M20 20l-4-4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>
        <p>No cases match the current filters.</p></div></td></tr>`;
      return;
    }
    body.innerHTML = rows
      .map((c) => {
        const stClass = STATUS_CLASS[c.status] || "st-nomatch";
        const stLabel = STATUS_LABEL[c.status] || c.status;
        const hex = RISK_HEX[c.risk_level] || "#7d8494";
        const pct = c.match_percent != null ? c.match_percent : 0;
        // Match Confidence replaces the subjective 0-100 risk score; severity is kept only as a colour label
        const confCell = c.hit_count > 0
          ? `<div class="score-cell">
               <span class="badge risk-${c.risk_level}" title="Severity">${c.risk_level}</span>
               <div class="score-bar"><i style="width:${pct}%;background:${hex}"></i></div>
               <span class="conf-pct">${pct}%</span>
             </div>`
          : `<span class="conf-none">No match</span>`;
        const caseIdCell = `<span class="mono">${escapeHtml(c.client_case_id || "—")}</span>`;
        // Per-case Continuous Monitoring toggle — stop/close with a single click.
        const mon = monByCase[c.id];
        const monOn = mon ? !!mon.active : false;
        const monCell = `<label class="switch sm mon-cell" title="${monOn ? "Continuous monitoring ON — click to stop" : "Continuous monitoring OFF — click to start"}">
            <input type="checkbox" data-mon-toggle ${monOn ? "checked" : ""} />
            <span class="switch-track"><span class="switch-thumb"></span></span>
          </label>`;
        return `<tr data-case="${escapeHtml(c.id)}" tabindex="0" role="button" aria-label="Open case ${escapeHtml(c.id)}">
          <td>${caseIdCell}</td>
          <td class="mono">${escapeHtml(c.inquiry_ref || "—")}</td>
          <td class="subj">${escapeHtml(c.subject_name)}</td>
          <td>${c.subject_type === "entity" ? "Corporate" : "Individual"}</td>
          <td>${confCell}</td>
          <td><span class="status ${stClass}">${escapeHtml(stLabel)}</span></td>
          <td style="white-space:nowrap;color:var(--text-2)">${escapeHtml(fmtDate(c.created_at))}</td>
          <td>${escapeHtml(c.owner || "—")}</td>
          <td>${monCell}</td>
        </tr>`;
      })
      .join("");

    $$("tr[data-case]", body).forEach((tr) => {
      const caseId = tr.dataset.case;
      const c = allCases.find((x) => x.id === caseId);
      const toggle = $("[data-mon-toggle]", tr);
      if (toggle) {
        // Don't let a toggle click bubble up and open the case.
        toggle.closest(".mon-cell").addEventListener("click", (e) => e.stopPropagation());
        toggle.addEventListener("change", () => toggleCaseMonitoring(c, toggle));
      }
      tr.addEventListener("click", (e) => {
        if (e.target.closest(".mon-cell")) return;
        openCase(caseId);
      });
      tr.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openCase(caseId); }
      });
    });
  }

  /* Start / stop continuous monitoring for a case straight from the ledger. */
  async function toggleCaseMonitoring(c, input) {
    if (!c) return;
    const mon = monByCase[c.id];
    input.disabled = true;
    try {
      if (input.checked) {
        if (mon) {
          await API.setMonitoring(mon.id, true);
          mon.active = 1;
        } else {
          const r = await API.scheduleMonitoring({
            case_id: c.id, subject_name: c.subject_name,
            frequency: "weekly", threshold: c.threshold || 0.85,
            entity: c.subject_type === "entity",
          });
          monByCase[c.id] = { id: r.monitoring_id, screening_id: c.id, active: 1 };
        }
        toast(`Continuous monitoring started for ${c.subject_name}.`, "ok");
        logActivity(`Continuous monitoring enabled for ${c.subject_name} (${c.id})`);
      } else {
        if (mon) { await API.setMonitoring(mon.id, false); mon.active = 0; }
        toast(`Continuous monitoring stopped for ${c.subject_name}.`, "");
        logActivity(`Continuous monitoring stopped for ${c.subject_name} (${c.id})`);
      }
      loadActivity();
    } catch (e) {
      toast(e.message, "err");
      input.checked = !input.checked; // revert on failure
    } finally {
      input.disabled = false;
    }
  }

  function initCaseFilters() {
    ["#fRisk", "#fType", "#fStatus"].forEach((s) =>
      $(s).addEventListener("change", applyCaseFilters)
    );
    let t;
    $("#caseSearch").addEventListener("input", () => {
      clearTimeout(t);
      t = setTimeout(applyCaseFilters, 120);
    });
    $("#fReset").addEventListener("click", () => {
      $("#caseSearch").value = "";
      $("#fRisk").value = ""; $("#fType").value = ""; $("#fStatus").value = "";
      applyCaseFilters();
    });
    const exp = $("#caseExport");
    if (exp) exp.addEventListener("click", exportCaseRegister);
  }

  async function refreshCaseCount() {
    if (!API || !API.isAuthenticated()) return;
    try {
      const { items } = await API.listCases(200, 0);
      allCases = (items || []).map((c) => ({ ...c, risk_level: normRisk(c.risk_level) }));
      const open = allCases.filter(
        (c) => c.status === "To Be Reviewed" || c.status === "Hit" || c.status === "Escalated"
      ).length;
      $("#caseCount").textContent = open;
      // MLRO review queue: cases currently sitting in Escalated, awaiting compliance sign-off.
      const escalated = allCases.filter((c) => c.status === "Escalated").length;
      const escBadge = $("#escalatedCount");
      if (escBadge) {
        escBadge.textContent = escalated;
        escBadge.hidden = escalated === 0;
      }
    } catch (_) {
      /* silent — count is non-critical */
    }
  }

  // clicking a ledger row transitions into the full analyst view: OSINT tabs, accordion match list, disposition actions, audit trail
  let activeCase = null;

  function showLedger() {
    $("#view-cases").classList.remove("showing-detail");
    const d = $("#caseDetail");
    d.hidden = true;
    d.innerHTML = "";
    activeCase = null;
  }

  async function openCase(caseId) {
    const view = $("#view-cases");
    const panel = $("#caseDetail");
    view.classList.add("showing-detail");
    panel.hidden = false;
    panel.innerHTML = `<div class="case-loading"><span class="spinner"></span> Loading case ${escapeHtml(caseId)}…</div>`;
    panel.scrollIntoView({ behavior: "smooth", block: "start" });
    try {
      const [detail, audit, googleDispositions] = await Promise.all([
        API.getCase(caseId),
        API.listAudit(100, caseId).catch(() => ({ items: [] })),
        API.getGoogleDispositions(caseId).catch(() => ({ items: [] })),
      ]);
      activeCase = detail;
      renderCaseDetail(detail, audit.items || [], googleDispositions.items || []);
    } catch (e) {
      panel.innerHTML = `<div class="case-detail-head">
        <button class="btn btn-ghost btn-sm" data-back>← Back to ledger</button></div>
        <div class="empty-state"><p>${escapeHtml(e.message)}</p></div>`;
      $("[data-back]", panel).addEventListener("click", showLedger);
    }
  }

  function prettyAction(a) {
    return ({
      SCREEN_PERFORMED: "Screening performed", DISPOSITION: "Disposition applied",
      ESCALATION: "Escalated to compliance", STATUS_CHANGE: "Status changed",
      REPORT_GENERATED: "Report generated", MONITOR_SCHEDULE: "Monitoring scheduled",
      MONITOR_TOGGLE: "Monitoring toggled", WHITELIST_ADD: "Whitelisted (good guy)",
      GOOGLE_DISPOSITION: "Google result closed",
    })[a] || a.replace(/_/g, " ");
  }

  const RESOLUTION_STATUS_LABEL = {
    FALSE_POSITIVE: "False Positive", TRUE_MATCH: "Confirmed True Match",
    PARTIAL_MATCH: "Partial Match", POTENTIAL_MATCH: "Partial Match", ESCALATED: "Confirmed True Match",
  };
  const RESOLUTION_STATUS_CLASS = {
    FALSE_POSITIVE: "th-badge-cleared", TRUE_MATCH: "th-badge-truematch",
    PARTIAL_MATCH: "th-badge-partial", POTENTIAL_MATCH: "th-badge-partial", ESCALATED: "th-badge-truematch",
  };

  // A bulk "close all" writes one disposition row per hit with an identical
  // timestamp/disposition/justification/analyst — collapse those runs into a
  // single display entry (with a ×N count) rather than repeating it. Purely
  // cosmetic: the raw rows are untouched, so §4 open-hit bookkeeping elsewhere
  // (which reads the raw array) is unaffected.
  function groupResolutions(rows, source) {
    const grouped = [];
    for (const d of (rows || []).slice().reverse()) {
      const last = grouped[grouped.length - 1];
      if (last && last.created_at === d.created_at && last.disposition === d.disposition
          && last.justification === d.justification && last.analyst === d.analyst) {
        last.count++;
      } else {
        grouped.push({ ...d, count: 1, source });
      }
    }
    return grouped;
  }

  function auditEntryHtml(r) {
    let payload = {};
    try { payload = JSON.parse(r.payload || "{}"); } catch (_) { /* ignore */ }
    const detail = payload.justification || payload.status || payload.disposition ||
      (payload.risk_level ? `${normRisk(payload.risk_level)} · ${payload.hit_count || 0} hit(s)` : "");
    return `<div class="tl-item">
      <span class="tl-dot"></span>
      <div class="tl-body">
        <div class="tl-line"><strong>${escapeHtml(prettyAction(r.action))}</strong>
          <span class="tl-actor">${escapeHtml(r.actor)}</span></div>
        ${detail ? `<div class="tl-detail">${escapeHtml(String(detail))}</div>` : ""}
        <div class="tl-time">${escapeHtml(fmtDate(r.recorded_at))} · <span class="mono">#${r.seq}</span></div>
      </div>
    </div>`;
  }

  function resolutionEntryHtml(d) {
    const label = RESOLUTION_STATUS_LABEL[d.disposition] || d.disposition;
    const cls = RESOLUTION_STATUS_CLASS[d.disposition] || "th-badge-partial";
    return `<div class="tl-item tl-item-resolution">
      <span class="tl-dot tl-dot-resolution"></span>
      <div class="tl-body">
        <div class="tl-line tl-line-resolution">
          <span class="th-badge ${cls}">${escapeHtml(label)}</span>${d.count > 1 ? `<span class="ch-count" title="${d.count} identical closures collapsed">×${d.count}</span>` : ""}
          <span class="tl-time">${escapeHtml(fmtDate(d.created_at))}</span>
        </div>
        <div class="tl-resolution-meta">
          <span class="tl-source">${escapeHtml(d.source)}</span>
          <span class="tl-actor tl-actor-resolution">
            <svg viewBox="0 0 20 20" fill="none"><circle cx="10" cy="7" r="3" stroke="currentColor" stroke-width="1.4"/><path d="M4.5 16c1-3 3.2-4.5 5.5-4.5s4.5 1.5 5.5 4.5" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>
            ${escapeHtml(d.analyst || "Unknown analyst")}
          </span>
        </div>
        ${d.justification ? `<div class="tl-reason">${escapeHtml(d.justification)}</div>` : ""}
      </div>
    </div>`;
  }

  /* Unified Case History and Audit Trail (§2 unification): merges standard
     operational audits (screens run, statuses changed) with explicit hit
     resolution events (watchlist/sanctions and Google closures) into a single
     reverse-chronological timeline. Resolution entries render with a distinct
     layout (institutional status badge, source, analyst attribution, and
     justification block) so they stand apart from routine audit log lines. */
  function caseHistoryTimeline(auditRows, disps, googleDispositions) {
    const auditEntries = (auditRows || []).map((r) => ({ time: r.recorded_at, html: auditEntryHtml(r) }));
    const resolutionEntries = [
      ...groupResolutions(disps, "Watchlists & Sanctions"),
      ...groupResolutions(googleDispositions, "Google Screening"),
    ].map((d) => ({ time: d.created_at, html: resolutionEntryHtml(d) }));

    const entries = [...auditEntries, ...resolutionEntries]
      .sort((a, b) => String(b.time).localeCompare(String(a.time)));

    if (!entries.length) {
      return `<p class="hint">No audit entries or closures recorded for this case yet.</p>`;
    }
    return `<div class="timeline">${entries.map((e) => e.html).join("")}</div>`;
  }

  /* ── RISK Summary (per-case, per name variation) ──
     One token-aware screen covers every written form of the subject's name;
     this table makes that explicit: one row per name variation, one column per
     source category. Badges are hit- and adjudication-aware, and each row
     expands to show exactly which hits that written form triggered. */
  const ENTITY_SUFFIXES = [
    ["llc", "limited liability company"],
    ["llp", "limited liability partnership"],
    ["plc", "public limited company"],
    ["inc", "incorporated"],
    ["corp", "corporation"],
    ["ltd", "limited"],
    ["lp", "limited partnership"],
    ["co", "company"],
  ];

  function titleCaseWords(s) {
    return s.replace(/\b[a-z]/g, (ch) => ch.toUpperCase());
  }

  function nameVariations(name, subjectType) {
    const clean = (name || "").trim().replace(/\s+/g, " ").replace(/[.,\s]+$/, "");
    if (!clean) return [];
    const out = [];
    const push = (v) => {
      v = (v || "").trim().replace(/\s+/g, " ");
      if (v && !out.some((x) => x.toLowerCase() === v.toLowerCase())) out.push(v);
    };
    push(clean);
    if (subjectType === "entity") {
      const norm = clean.replace(/[.,]/g, "");
      const lower = norm.toLowerCase();
      let base = null, abbr = null, full = null;
      for (const [a, f] of ENTITY_SUFFIXES) {
        if (lower.endsWith(" " + f)) { base = norm.slice(0, norm.length - f.length); abbr = a; full = f; break; }
        if (lower.endsWith(" " + a)) { base = norm.slice(0, norm.length - a.length); abbr = a; full = f; break; }
      }
      if (base) {
        base = base.replace(/[\s,]+$/, "");
        push(base);
        push(`${base} ${abbr.toUpperCase()}`);
        push(`${base} ${titleCaseWords(full)}`);
      } else {
        push(`${norm} LLC`);
        push(`${norm} Limited Liability Company`);
      }
    } else {
      const parts = clean.split(" ");
      if (parts.length >= 2) {
        push(`${parts[parts.length - 1]}, ${parts.slice(0, -1).join(" ")}`);
        if (parts.length > 2) push(`${parts[0]} ${parts[parts.length - 1]}`);
      }
    }
    return out.slice(0, 4);
  }

  /* Canonical spellings for corporate suffixes: expanded phrases fold into
     their abbreviation so "Limited Liability Company" and "LLC" tokenize
     identically and suffix wording never skews attribution. Phrases first —
     "limited liability company" must fold before the bare "limited"/"company". */
  const RS_SUFFIX_CANON = [
    [/\blimited liability partnership\b/g, "llp"],
    [/\blimited liability company\b/g, "llc"],
    [/\bpublic limited company\b/g, "plc"],
    [/\blimited partnership\b/g, "lp"],
    [/\bincorporated\b/g, "inc"],
    [/\bcorporation\b/g, "corp"],
    [/\blimited\b/g, "ltd"],
    [/\bcompany\b/g, "co"],
  ];

  /* Lowercase, strip diacritics (NFKD), map "&"->"and", collapse punctuation,
     then (unless canon=false) canonicalize suffix wording, so a dotted suffix
     and its written-out form produce identical tokens. The non-canonical form
     is kept as a tiebreaker: it preserves how the name was actually written. */
  function rsNormalize(s, canon = true) {
    let out = String(s || "")
      .toLowerCase()
      .normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
      .replace(/&/g, " and ")
      .replace(/[^a-z0-9]+/g, " ")
      .trim().replace(/\s+/g, " ")
      // Fold dotted abbreviations and initials: "l l c" (from "L.L.C.") -> "llc".
      .replace(/\b(?:[a-z] )+[a-z]\b/g, (run) => run.replace(/ /g, ""));
    if (canon) RS_SUFFIX_CANON.forEach(([re, c]) => { out = out.replace(re, c); });
    return out;
  }

  function rsTokens(s, canon = true) {
    return new Set(rsNormalize(s, canon).split(" ").filter(Boolean));
  }

  /* Bounded Levenshtein for typo tolerance: distance ≤1 counts as a match for
     tokens of 5–7 chars, ≤2 for 8+; short tokens must match exactly. */
  function rsEditDistance(a, b, max) {
    if (Math.abs(a.length - b.length) > max) return max + 1;
    let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
    for (let i = 1; i <= a.length; i++) {
      const cur = [i];
      let rowMin = i;
      for (let j = 1; j <= b.length; j++) {
        cur[j] = Math.min(
          prev[j] + 1,
          cur[j - 1] + 1,
          prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1),
        );
        if (cur[j] < rowMin) rowMin = cur[j];
      }
      if (rowMin > max) return max + 1;
      prev = cur;
    }
    return prev[b.length];
  }

  function rsTokenMatches(token, tokenSet) {
    if (tokenSet.has(token)) return true;
    const tol = token.length >= 8 ? 2 : token.length >= 5 ? 1 : 0;
    if (!tol) return false;
    for (const other of tokenSet) {
      if (rsEditDistance(token, other, tol) <= tol) return true;
    }
    return false;
  }

  function rsJaccard(vt, mt) {
    let shared = 0;
    vt.forEach((t) => { if (rsTokenMatches(t, mt)) shared++; });
    return shared / Math.max(1, vt.size + mt.size - shared);
  }

  /* Attribute a hit to the written form it most resembles: typo-tolerant
     Jaccard overlap over canonicalized tokens. Canonicalization makes "LLC"
     and "Limited Liability Company" rows tie, so ties break on the raw
     (non-canonical) spelling — the hit lands on the row written the way the
     source actually wrote it. Always returns an index (the as-screened
     variant on a total miss), so no hit is ever dropped from the summary.
     Variant token sets are precomputed once per render via rsVariantToks. */
  function rsVariantToks(variants) {
    return variants.map((v) => ({ canon: rsTokens(v), raw: rsTokens(v, false) }));
  }

  function rsBestVariant(variantToks, matchedName) {
    const mtCanon = rsTokens(matchedName);
    const mtRaw = rsTokens(matchedName, false);
    let best = 0, bestScore = -1, bestRaw = -1;
    variantToks.forEach((vt, i) => {
      const score = rsJaccard(vt.canon, mtCanon);
      if (score < bestScore - 1e-9) return;
      const raw = rsJaccard(vt.raw, mtRaw);
      if (score > bestScore + 1e-9 || raw > bestRaw + 1e-9) {
        bestScore = score; bestRaw = raw; best = i;
      }
    });
    return best;
  }

  /* Category buckets follow the 10-tier taxonomy: tier 9 / ADVERSE_MEDIA is
     Adverse Media, tier 6 / REGULATORY is enforcement Press Releases, and
     everything else is a Watchlist & Sanctions source. */
  function rsCategory(m) {
    if (m.category === "ADVERSE_MEDIA" || m.source_list_tier === 9) return "adverse";
    if (m.category === "REGULATORY" || m.source_list_tier === 6) return "press";
    return "watchlist";
  }

  function rsClosedSet(c) {
    const s = new Set();
    let lastClosing = null;
    (c.dispositions || []).forEach((d) => {
      if (!["FALSE_POSITIVE", "TRUE_MATCH"].includes(d.disposition)) return;
      lastClosing = d;
      if (d.match_entity_id) s.add(d.match_entity_id);
    });
    // "*" only via a bulk adjudication that is the LATEST closing action, or a closed case status — mirrors caseOpenMatches
    if (lastClosing && !lastClosing.match_entity_id) s.add("*");
    if (["Cleared", "Blocked"].includes(c.status)) s.add("*");
    return s;
  }

  /* §4: count unadjudicated hits from the disposition ledger ALONE — the
     stored status is deliberately ignored here, because this is the check
     that decides whether that status is even allowed to claim closure. A
     case-level closing disposition adjudicates everything; otherwise a match
     is closed only by its own hit-level disposition (a match with no
     entity_id can never be closed implicitly). */
  function caseOpenMatches(c) {
    // a case-level closing disposition is a bulk adjudication only when it's the LATEST closing action — matches the server exactly
    const closed = new Set();
    let lastClosing = null;
    (c.dispositions || []).forEach((d) => {
      if (!["FALSE_POSITIVE", "TRUE_MATCH"].includes(d.disposition)) return;
      lastClosing = d;
      if (d.match_entity_id) closed.add(d.match_entity_id);
    });
    if (lastClosing && !lastClosing.match_entity_id) return 0;
    return (c.matches || []).filter((m) => !m.entity_id || !closed.has(m.entity_id)).length;
  }

  function rsIsClosed(closed, entityId) {
    return closed.has("*") || (entityId && closed.has(entityId));
  }

  /* Cells track hits by match INDEX (`_i`), never by entity id: an index
     exists for every hit — including ones with no entity_id — so a lingering
     unadjudicated hit can never be silently counted as cleared (§4). */
  function rsCell(hits, closed) {
    if (!hits.length) return `<td class="rs-cell"><span class="rs-pill rs-clear">✓ No Results</span></td>`;
    const idxs = hits.map((m) => m._i);
    const hot = hits.filter((m) => m.match_percent >= DIRECT_CUTOFF).map((m) => m._i);
    const open = hits.filter((m) => !rsIsClosed(closed, m.entity_id));
    const attrs = ` data-idxs="${idxs.join(",")}" data-hot="${hot.join(",")}"`;
    if (!open.length) return `<td class="rs-cell"${attrs}><span class="rs-pill rs-clear">✓ ${hits.length} Cleared</span></td>`;
    const danger = open.some((m) => m.match_percent >= DIRECT_CUTOFF);
    return `<td class="rs-cell"${attrs}><span class="rs-pill ${danger ? "rs-danger" : "rs-warn"}">${open.length} Open Hit${open.length === 1 ? "" : "s"}</span></td>`;
  }

  const RS_CATS = [
    ["watchlist", "Watchlists & Sanctions"],
    ["press", "Press Releases"],
    ["adverse", "Adverse Media"],
  ];

  function rsDetail(variant, bucket, closed) {
    const total = RS_CATS.reduce((n, [k]) => n + bucket[k].length, 0);
    if (!total) {
      return `<div class="rs-detail-clear">
          <svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2"/><path d="M8 12.5 11 15.5 16.5 9" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
          All three source categories returned no results for “${escapeHtml(variant)}”.
        </div>`;
    }
    return RS_CATS.map(([key, label]) => {
      const hits = bucket[key];
      if (!hits.length) return "";
      const lines = hits.map((m) => {
        const isClosed = rsIsClosed(closed, m.entity_id);
        return `<button type="button" class="rs-hit" data-jump="${m._i}" title="View this match in the list below">
            <span class="rs-hit-name">${escapeHtml(m.matched_name)}</span>
            <span class="rs-hit-pct">${m.match_percent}%</span>
            <span class="rs-hit-src">${escapeHtml(m.source_list_code || m.source || "")}</span>
            <span class="rs-pill rs-mini ${isClosed ? "rs-clear" : "rs-warn"}" data-hit-stat data-idx="${m._i}">${isClosed ? "✓ Cleared" : "Open"}</span>
          </button>`;
      }).join("");
      return `<div class="rs-detail-group"><span class="rs-detail-lab">${label}</span>${lines}</div>`;
    }).join("");
  }

  function riskSummaryTable(c) {
    const variants = nameVariations(c.subject_name, c.subject_type);
    if (!variants.length) return "";
    const variantToks = rsVariantToks(variants);  // tokenize once, not per hit
    const buckets = variants.map(() => ({ watchlist: [], press: [], adverse: [] }));
    // `_i` mirrors the data-idx stamped on each accordion row by matchesPanel — both walk the same c.matches array in order
    (c.matches || []).forEach((m, i) => {
      buckets[rsBestVariant(variantToks, m.matched_name)][rsCategory(m)].push({ ...m, _i: i });
    });
    const closed = rsClosedSet(c);
    const searchDate = new Date(c.created_at).toLocaleDateString(undefined, {
      year: "numeric", month: "long", day: "numeric",
    });
    const rows = variants.map((v, i) => `
      <tr class="rs-row" data-rs="${i}" tabindex="0" role="button" aria-expanded="false"
          aria-controls="rs-detail-${i}" title="View details for this name variation">
        <td class="rs-name">
          <span class="rs-name-inner">
            <svg class="rs-chev" viewBox="0 0 20 20" fill="none"><path d="M7 5l5 5-5 5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>
            ${escapeHtml(v)}${i === 0 ? ' <span class="rs-tag">As screened</span>' : ""}
          </span>
        </td>
        ${rsCell(buckets[i].watchlist, closed)}
        <td class="rs-date">${escapeHtml(searchDate)}</td>
      </tr>
      <tr class="rs-detail-tr" id="rs-detail-${i}" data-rs-detail="${i}">
        <td colspan="3">
          <div class="rs-detail-wrap" inert>
            <div class="rs-detail-inner">${rsDetail(v, buckets[i], closed)}</div>
          </div>
        </td>
      </tr>`).join("");
    return `
      <div class="panel rs-panel">
        <div class="rs-head-row">
          <h3>RISK Summary</h3>
          <span class="hint">One token-aware screen covers every written form below — select a row to view its details.</span>
        </div>
        <div class="rs-scroll">
          <table class="rs-table">
            <thead><tr>
              <th class="rs-th-name">Name Variation</th>
              <th class="rs-th-cat">Watchlists &amp; Sanctions<span class="rs-help" tabindex="0"
                title="Government watchlists plus global and local sanctions, terrorism, PEP and criminal lists (source tiers 1–5, 7–8, 10).">?</span></th>
              <th class="rs-th-date">Search Date</th>
            </tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>`;
  }

  function wireRiskSummary(el) {
    $$(".rs-row", el).forEach((row) => {
      const toggle = () => {
        const detail = $(`[data-rs-detail="${row.dataset.rs}"]`, el);
        if (!detail) return;
        const open = !detail.classList.contains("open");
        detail.classList.toggle("open", open);
        row.classList.toggle("open", open);
        row.setAttribute("aria-expanded", String(open));
        // collapsed content animates shut via CSS grid-rows; `inert` keeps its buttons out of the tab order while hidden
        const wrap = $(".rs-detail-wrap", detail);
        if (wrap) wrap.inert = !open;
      };
      row.addEventListener("click", toggle);
      row.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); }
      });
    });
    // Jump from a summary hit straight to its accordion row in the match list.
    $$("[data-jump]", el).forEach((btn) =>
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const mrow = $(`.mrow[data-idx="${CSS.escape(btn.dataset.jump)}"]`, el);
        if (!mrow) return;
        const group = mrow.closest(".mgroup");
        if (group) group.classList.add("open");
        mrow.scrollIntoView({ behavior: "smooth", block: "center" });
        mrow.classList.remove("rs-flash");
        void mrow.offsetWidth; // restart the flash animation on repeat jumps
        mrow.classList.add("rs-flash");
      }));
  }

  function renderCaseDetail(c, audit, googleDispositions = []) {
    c.risk_level = normRisk(c.risk_level);
    // §4: closure is DERIVED, never trusted — a stored closed status with open hits still renders as open for adjudication
    const openMatches = caseOpenMatches(c);
    if (["Cleared", "Blocked"].includes(c.status) && openMatches > 0) {
      c.status = "To Be Reviewed";
    }
    const hasHits = (c.hit_count || 0) > 0;
    const stLabel = STATUS_LABEL[c.status] || c.status;
    const stClass = STATUS_CLASS[c.status] || "st-nomatch";

    // Per-case micro-dashboard: matches found, false positives, cases closed.
    const disps = c.dispositions || [];

    // MLRO-facing: the analyst's own words from the moment they escalated —
    // surfaced separately from the audit trail so a reviewer doesn't have to
    // dig through every status change to find why this case is in their queue.
    const mlroReview = c.status === "Escalated";
    const escDisp = mlroReview
      ? [...disps].reverse().find((d) => d.disposition === "ESCALATED")
      : null;
    const escalationBlock = escDisp
      ? `<div class="panel escalation-rationale">
           <h3>Escalation Rationale</h3>
           <p class="hint">Analyst justification recorded when this case was escalated for MLRO review.</p>
           <div class="esc-rationale-quote">
             <p class="esc-rationale-text">${escapeHtml(escDisp.justification)}</p>
           </div>
           <div class="esc-rationale-badges">
             <span class="esc-badge">Escalated by: ${escapeHtml(escDisp.analyst)}</span>
             <span class="esc-badge esc-badge-status">Status: Pending MLRO Review</span>
           </div>
           <div class="esc-rationale-date">${escapeHtml(fmtDate(escDisp.created_at))}</div>

           <div class="mlro-action-bar">
             <p class="mlro-action-lab">MLRO Decision</p>
             <button type="button" class="mlro-btn mlro-approve" data-mlro="APPROVE">
               <span class="mlro-emoji" aria-hidden="true">🟢</span>
               <span class="mlro-btn-text"><strong>Approve Case / True Match</strong><small>Confirm sanction/PEP match &amp; freeze/block</small></span>
             </button>
             <button type="button" class="mlro-btn mlro-discount" data-mlro="DISCOUNT">
               <span class="mlro-emoji" aria-hidden="true">🔴</span>
               <span class="mlro-btn-text"><strong>Discount / Close Case</strong><small>Override match as False Positive</small></span>
             </button>
             <button type="button" class="mlro-btn mlro-sendback" data-mlro="SENDBACK">
               <span class="mlro-emoji" aria-hidden="true">🟡</span>
               <span class="mlro-btn-text"><strong>Send Back to Analyst</strong><small>Request further EDD or documentation</small></span>
             </button>
           </div>
         </div>`
      : "";
    const falsePositives = disps.filter((d) => d.disposition === "FALSE_POSITIVE").length;
    const closed = disps.filter((d) => ["FALSE_POSITIVE", "TRUE_MATCH"].includes(d.disposition)).length
      + (["Cleared", "Blocked"].includes(c.status) && !disps.length ? 1 : 0);
    const microDash = `
      <div class="case-stats">
        <div class="case-stat">
          <span class="case-stat-num">${c.hit_count || 0}</span>
          <span class="case-stat-lab">Total Matches Found</span>
        </div>
        <div class="case-stat">
          <span class="case-stat-num">${falsePositives}</span>
          <span class="case-stat-lab">False Positives</span>
        </div>
        <div class="case-stat">
          <span class="case-stat-num">${closed}</span>
          <span class="case-stat-lab">Cases Closed</span>
        </div>
      </div>`;

    const clearanceOrMatches = hasHits
      ? matchesPanel(c.matches)
      : `<div class="cleared cleared-lg">
           <svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2"/><path d="M8 12.5 11 15.5 16.5 9" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
           <div><h3>No sanctions or adverse media found. Onboarding may proceed.</h3>
           <p>This subject returned zero hits in ${(c.threshold || 0.85) >= 0.95 ? "Exact" : "Fuzzy"} match mode. The case is <strong>Clear</strong> — no analyst disposition is required.</p></div>
         </div>`;

    // Once a case is under MLRO review, the risk-level recommendation is stale —
    // the open question is no longer "how risky is this" but "what does the MLRO decide."
    const recommendationText = mlroReview
      ? "MLRO Decision Required. Review analyst escalation rationale and render final decision (Approve, Reject/Discount, or Request Information)."
      : c.recommendation;
    const recBlock = recommendationText
      ? `<div class="res-rec${mlroReview ? " res-rec-mlro" : ""}" style="border-left-color:${mlroReview ? RISK_HEX.HIGH : (RISK_HEX[c.risk_level] || "#7d8494")}">
           <strong>Recommendation:</strong> ${escapeHtml(recommendationText)}
         </div>`
      : "";

    $("#caseDetail").innerHTML = `
      <div class="case-detail-head">
        <button class="btn btn-ghost btn-sm" data-back>← Back to ledger</button>
        <div class="case-detail-actions">
          <button class="btn btn-sm btn-primary" data-report>
            <svg viewBox="0 0 20 20" fill="none"><path d="M6 2.5h5l3 3v11a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1v-13a1 1 0 0 1 1-1Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><path d="M11 2.5v3h3M7.5 11h5M7.5 13.5h5" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>
            Export Case as PDF
          </button>
        </div>
      </div>

      <div class="case-hero">
        <div>
          <div class="case-hero-top">
            <span class="badge lg risk-${c.risk_level}">${c.risk_level}</span>
            <span class="status ${stClass}">${escapeHtml(stLabel)}</span>
            ${c.escalate ? '<span class="escalate-flag">Escalation recommended</span>' : ""}
          </div>
          <h2 class="case-subject">${escapeHtml(c.subject_name)}</h2>
          <div class="case-meta">
            ${c.client_case_id ? `Case ID <strong>${escapeHtml(c.client_case_id)}</strong> · ` : ""}
            ${c.inquiry_ref ? `Ref <strong>${escapeHtml(c.inquiry_ref)}</strong> · ` : ""}
            ${c.subject_type === "entity" ? "Corporate" : "Individual"}
            · ${escapeHtml(fmtDate(c.created_at))}
          </div>
        </div>
        <div class="case-conf">
          <span class="case-conf-num">${hasHits ? c.match_percent + "%" : "—"}</span>
          <span class="case-conf-lab">${hasHits ? "Match Confidence" : "No match"}</span>
        </div>
      </div>

      ${microDash}

      ${riskSummaryTable(c)}

      <div class="check-tabs" role="tablist">
        <button class="check-tab active" data-check="kilalanin" role="tab">Kilalanin Screening</button>
        <button class="check-tab" data-check="google" role="tab">Google Search</button>
        <button class="check-tab" data-check="ai" role="tab">AI Search</button>
        <span class="ct-spacer"></span>
        <button class="btn btn-primary btn-sm" data-download-all title="Compile all four reports into one ZIP">
          <svg viewBox="0 0 20 20" fill="none"><path d="M10 3v9m0 0 3.5-3.5M10 12 6.5 8.5M4 15h12" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
          Download All Reports
        </button>
      </div>

      <div class="check-panel active" data-panel="kilalanin">
        ${recBlock}
        ${clearanceOrMatches}
      </div>
      <div class="check-panel" data-panel="google" hidden></div>
      <div class="check-panel" data-panel="ai" hidden></div>

      <div class="case-history-row${escalationBlock ? " has-escalation" : ""}">
        ${escalationBlock}
        <div class="panel case-history">
          <h3>Case History and Audit Trail</h3>
          ${caseHistoryTimeline(audit, disps, googleDispositions)}
        </div>
      </div>`;

    wireCaseDetail(c);
  }

  function wireCaseDetail(c) {
    const el = $("#caseDetail");
    $("[data-back]", el).addEventListener("click", showLedger);
    wireRiskSummary(el);

    const report = $("[data-report]", el);
    if (report) report.addEventListener("click", () =>
      API.downloadReport(c.id).catch((e) => toast(e.message, "err")));

    $$("[data-disp-open]", el).forEach((btn) => btn.addEventListener("click", () => {
      const checkedRows = $$(".mrow:not(.closed)", el).filter((r) => $(".mrow-check input", r).checked);
      const entityIds = checkedRows.map((r) => r.dataset.entity).filter(Boolean);
      if (checkedRows.length && !entityIds.length) {
        toast("These matches carry no entity reference and can't be closed individually — clear the selection to record a case-wide disposition instead.", "err");
        return;
      }
      caseDisposition(c, entityIds);
    }));

    $$("[data-mlro]", el).forEach((btn) => btn.addEventListener("click", () => mlroAction(c, btn.dataset.mlro)));

    // OSINT tabs + interactive match list (moved here from the workspace, #3).
    const caseResult = {
      case_id: c.id,
      subject_name: c.subject_name,
      risk_level: c.risk_level,
      threshold: c.threshold,
      matches: c.matches || [],
      top_match_percent: c.match_percent,
    };
    osint.result = caseResult; osint.google = null; osint.ai = null;
    osint.googleLoading = false; osint.aiLoading = false;
    wireCheckTabs(caseResult, el);
    wireMatchPanel(el);

    // restores adjudication state onto accordion rows so the DOM agrees with the ledger (§4)
    const closed = rsClosedSet(c);
    $$(".mrow", el).forEach((r) => {
      const m = (c.matches || [])[Number(r.dataset.idx)];
      if (m && rsIsClosed(closed, m.entity_id)) r.classList.add("closed");
    });
  }

  /* entityIds: matches the analyst checked in the list. Non-empty ⇒ scope
     False Positive/True Match to just those hits (one disposition call per
     entity, §4 hit-level closure); empty ⇒ a case-wide bulk disposition.
     Escalate always escalates the whole case — the API has no per-hit form. */
  async function caseDisposition(c, entityIds = []) {
    const scoped = entityIds.length > 0;
    const choice = await openModal({
      title: scoped ? `Record disposition for ${entityIds.length} selected match${entityIds.length === 1 ? "" : "es"}` : "Record disposition",
      body: scoped
        ? "Select a resolution status and record a mandatory justification. False Positive / True Match apply only to the selected match(es); Escalate always escalates the whole case. This is written to the tamper-evident audit ledger."
        : "Select a resolution status and record a mandatory justification. This is written to the tamper-evident audit ledger.",
      confirmText: "Record Disposition",
      statusOptions: [
        { value: "FALSE_POSITIVE", label: "Close as False Positive" },
        { value: "TRUE_MATCH", label: "Confirm True Match" },
        { value: "ESCALATE", label: "Escalate to Compliance" },
      ],
      input: { placeholder: "Justification (required)…", minLength: 3,
               error: "A justification is required to record this disposition." },
    });
    if (!choice) return;
    const { status: action, reason: justification } = choice;
    const isFP = action === "FALSE_POSITIVE";
    try {
      if (action === "ESCALATE") {
        await API.escalate(c.id, justification);
        toast("Case escalated to compliance officer.", "ok");
      } else if (scoped) {
        for (const eid of entityIds) {
          await API.setDisposition(c.id, action, justification, { matchEntityId: eid, whitelist: isFP });
        }
        toast(`${entityIds.length} match${entityIds.length === 1 ? "" : "es"} ${action === "TRUE_MATCH" ? "confirmed as true match" : "closed as false positive"}.`, "ok");
      } else {
        await API.setDisposition(c.id, action, justification, { whitelist: isFP });
        toast(action === "TRUE_MATCH" ? "Recorded as confirmed true match." : "Closed as false positive.", "ok");
      }
      logActivity(`Case ${c.id} ${action === "ESCALATE" ? "escalated" : action === "TRUE_MATCH" ? "confirmed as true match" : "closed as false positive"}${scoped ? ` (${entityIds.length} match(es))` : ""} by ${currentUserName()}`);
      openCase(c.id);          // re-render with the new status + fresh audit trail
      refreshCaseCount();
      loadActivity();
    } catch (e) {
      toast(e.message, "err");
    }
  }

  const MLRO_ACTIONS = {
    APPROVE: {
      title: "Approve Case — Confirm True Match",
      body: "This confirms the sanction/PEP match as genuine. The case will be closed as <strong>Blocked</strong> and the subject frozen pending compliance action.",
      confirmText: "Approve & Block",
      danger: true,
      placeholder: "Justification for confirming the match (required)…",
    },
    DISCOUNT: {
      title: "Discount / Close Case",
      body: "This overrides the match as a false positive and closes the case as <strong>Cleared</strong>.",
      confirmText: "Discount & Close",
      placeholder: "Justification for discounting the match (required)…",
    },
    SENDBACK: {
      title: "Send Back to Analyst",
      body: "The case leaves the MLRO queue and reopens as <strong>To Be Reviewed</strong> so the analyst can gather what you're requesting.",
      confirmText: "Send Back",
      placeholder: "What additional EDD or documentation is required (required)…",
    },
  };

  /* The three supervisory decisions available once a case is sitting in the
     MLRO queue (status === Escalated) — deliberately separate from the
     generic Record Disposition flow, which still handles hit-level closes. */
  async function mlroAction(c, kind) {
    const cfg = MLRO_ACTIONS[kind];
    if (!cfg) return;
    const justification = await openModal({
      title: cfg.title, body: cfg.body, confirmText: cfg.confirmText, danger: !!cfg.danger,
      input: { placeholder: cfg.placeholder, minLength: 3, error: "A justification is required." },
    });
    if (!justification) return;
    try {
      if (kind === "APPROVE") {
        await API.setDisposition(c.id, "TRUE_MATCH", justification);
        toast("Case approved as a confirmed true match — Blocked.", "ok");
      } else if (kind === "DISCOUNT") {
        await API.setDisposition(c.id, "FALSE_POSITIVE", justification, { whitelist: true });
        toast("Case discounted as false positive — Cleared.", "ok");
      } else {
        await API.changeStatus(c.id, "To Be Reviewed", justification);
        toast("Case sent back to the analyst for further review.", "ok");
      }
      const verb = kind === "APPROVE" ? "approved as true match"
        : kind === "DISCOUNT" ? "discounted as false positive" : "sent back to analyst";
      logActivity(`Case ${c.id} ${verb} by ${currentUserName()} (MLRO review)`);
      openCase(c.id);
      refreshCaseCount();
      loadActivity();
    } catch (e) {
      toast(e.message, "err");
    }
  }

  // streams recent tenant events into the console, newest first; merges server events with locally logged ones
  function activityText(e) {
    const actor = e.actor || "Someone";
    switch (e.kind) {
      case "screen":
        return e.hit_count > 0
          ? `Analyst ${actor} executed screening on ${e.subject} (${e.match_percent}% match)`
          : `Analyst ${actor} screened ${e.subject} — no match`;
      case "disposition":
        return `Case ${e.case_id || ""} dispositioned by ${actor}`.trim();
      case "escalation":
        return `Case ${e.case_id || ""} status updated to Escalated`.trim();
      case "user_approved":
        return `Admin ${actor} approved user registration for ${e.subject}`;
      case "user_declined":
        return `Admin ${actor} declined access for ${e.subject}`;
      case "user_pending":
        return `New registration ${e.subject} awaiting approval`;
      default:
        return e.text || "Activity";
    }
  }

  const ACTIVITY_ICONS = {
    screen: '<svg viewBox="0 0 20 20" fill="none"><circle cx="9" cy="9" r="5" stroke="currentColor" stroke-width="1.5"/><path d="M15 15l-2.5-2.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>',
    disposition: '<svg viewBox="0 0 20 20" fill="none"><circle cx="10" cy="10" r="7.5" stroke="currentColor" stroke-width="1.5"/><path d="M6.5 10.5 9 13l4.5-5.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    escalation: '<svg viewBox="0 0 20 20" fill="none"><path d="M10 15V5M6.5 8.5 10 5l3.5 3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    user_approved: '<svg viewBox="0 0 20 20" fill="none"><circle cx="8" cy="6.5" r="3" stroke="currentColor" stroke-width="1.5"/><path d="M3 16c0-2.5 2.2-4 5-4 1 0 1.9.2 2.7.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/><path d="M12.5 14.5 14 16l3-3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    user_declined: '<svg viewBox="0 0 20 20" fill="none"><circle cx="8" cy="6.5" r="3" stroke="currentColor" stroke-width="1.5"/><path d="M3 16c0-2.5 2.2-4 5-4 1 0 1.9.2 2.7.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/><path d="M13 13l4 4M17 13l-4 4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>',
    user_pending: '<svg viewBox="0 0 20 20" fill="none"><circle cx="10" cy="10" r="7.5" stroke="currentColor" stroke-width="1.5"/><path d="M10 6v4l2.5 2" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  };

  /* Bold the tokens an analyst scans for (case ids, match strength). Applied
     to already-escaped text, so the injected tags are the only markup. */
  function activityMarkup(text) {
    return escapeHtml(text)
      .replace(/(CASE-\d+)/g, "<strong>$1</strong>")
      .replace(/(\d+% match)/g, "<strong>$1</strong>");
  }

  function renderActivity(serverItems) {
    const feed = $("#activityFeed");
    if (!feed) return;
    const server = (serverItems || activityCache).map((e) => ({
      text: activityText(e), ts: e.ts, kind: e.kind,
    }));
    const local = readActivity().map((e) => ({
      text: e.text, ts: new Date(e.at).toISOString(), kind: e.kind,
    }));
    // the same action arrives twice (local click-time log + server feed) — collapse identical text landing in the same minute
    const seen = new Set();
    const merged = [...server, ...local]
      .filter((e) => e.text)
      .sort((a, b) => new Date(b.ts) - new Date(a.ts))
      .filter((e) => {
        const key = e.text + "|" + String(e.ts || "").slice(0, 16);
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      })
      .slice(0, 12);
    if (!merged.length) {
      feed.innerHTML = `<div class="activity-empty">No recent activity yet — run a screening to see it stream here.</div>`;
      return;
    }
    feed.innerHTML = merged
      .map((e) => `<div class="activity-item">
        <span class="activity-ico ${e.kind ? "k-" + e.kind : ""}" aria-hidden="true">${ACTIVITY_ICONS[e.kind] || ACTIVITY_ICONS.screen}</span>
        <span class="activity-text">${activityMarkup(e.text)}</span>
        <span class="activity-time">${escapeHtml(relTime(e.ts))}</span>
      </div>`)
      .join("");
  }

  let activityCache = [];
  let activityTimer = null;

  async function loadActivity() {
    if (!API || !API.isAuthenticated() || !API.isActive()) return;
    try {
      const { items } = await API.getActivity(25);
      activityCache = items || [];
      renderActivity(activityCache);
    } catch (_) {
      renderActivity(); // fall back to local buffer
    }
  }

  function startActivityStream() {
    loadActivity();
    if (activityTimer) clearInterval(activityTimer);
    // Re-stamp relative times every 20s and pull fresh events.
    activityTimer = setInterval(loadActivity, 20000);
  }

  // Dashboard (Analytics + reporting period)
  function dashRange() { const s = $("#dashRange"); return s ? s.value : "all"; }

  async function loadAnalytics() {
    const body = $("#analyticsBody");
    body.innerHTML = `<div class="stat-grid">${Array.from({ length: 4 })
      .map(() => `<div class="stat"><div class="skeleton sk-line" style="width:50%"></div><div class="skeleton sk-line" style="width:70%;height:26px"></div></div>`)
      .join("")}</div>`;
    if (!requireApi()) {
      body.innerHTML = `<div class="empty-state"><p>Sign in to load the dashboard.</p></div>`;
      return;
    }
    try {
      const data = await API.getAnalytics(dashRange());
      renderAnalytics(data);
    } catch (e) {
      body.innerHTML = `<div class="empty-state"><p>${escapeHtml(e.message)}</p></div>`;
    }
  }

  function initDashboardFilters() {
    // The reporting-period selector drives the KPI window (day/month/year/all).
    const range = $("#dashRange");
    if (range) range.addEventListener("change", loadAnalytics);
  }

  function renderAnalytics(data) {
    const m = data.metrics || {};
    const dist = { ...(m.risk_distribution || {}) };
    if (dist.CRITICAL) {          // fold any legacy tier into HIGH (§3)
      dist.HIGH = (dist.HIGH || 0) + dist.CRITICAL;
      delete dist.CRITICAL;
    }
    const order = ["HIGH", "MEDIUM", "LOW", "CLEAR"];
    const distTotal = order.reduce((s, k) => s + (dist[k] || 0), 0) || 1;

    const stat = (label, val, sub, cls, icon) => `
      <div class="stat">
        <div class="k">${icon}${label}</div>
        <div class="v">${val}</div>
        <div class="d ${cls}">${sub}</div>
      </div>`;

    const iconScreen = '<svg viewBox="0 0 20 20" fill="none"><circle cx="9" cy="9" r="5" stroke="currentColor" stroke-width="1.5"/><path d="M15 15l-2.5-2.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>';
    const iconAlert = '<svg viewBox="0 0 20 20" fill="none"><path d="M10 2.5 2.5 16h15L10 2.5Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></svg>';
    const iconCheck = '<svg viewBox="0 0 20 20" fill="none"><circle cx="10" cy="10" r="7.5" stroke="currentColor" stroke-width="1.5"/><path d="M6.5 10.5 9 13l4.5-5.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    const iconEsc = '<svg viewBox="0 0 20 20" fill="none"><path d="M10 3v9M6.5 6.5 10 3l3.5 3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M4 15h12" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>';

    const alerts = m.alerts || 0;

    const statCards = `
      <div class="stat-grid">
        ${stat("Total Screenings", m.total_screenings || 0,
          `${(m.by_mode && m.by_mode.individual) || 0} indiv · ${(m.by_mode && m.by_mode.corporate) || 0} corp · ${(m.by_mode && m.by_mode.batch) || 0} batch`,
          "flat", iconScreen)}
        ${stat("Alerts Returned", alerts, `${m.alert_rate || 0}% alert rate`, alerts ? "down" : "up", iconAlert)}
        ${stat("False Positives Closed", m.false_positives_closed || 0, `${m.true_matches || 0} confirmed true matches`, "up", iconCheck)}
        ${stat("Escalated Cases", m.escalated || 0, `${m.recommended_escalations || 0} system-recommended`, m.escalated ? "down" : "flat", iconEsc)}
      </div>`;

    const distRows = order
      .map((k) => {
        const n = dist[k] || 0;
        const pct = distTotal ? (n / distTotal) * 100 : 0;
        // Floor non-zero bars at 4% so a single case in a large book stays visible.
        const w = n ? Math.max(pct, 4) : 0;
        return `<div class="dist-row">
          <span class="lab"><span class="badge risk-${k}">${k}</span></span>
          <div class="dist-bar"><div class="dist-fill" style="width:${w}%;background:${RISK_HEX[k]}"></div></div>
          <span class="num">${n}${n ? `<span class="pct">${Math.round(pct)}%</span>` : ""}</span>
        </div>`;
      })
      .join("");

    const banner = alerts
      ? `<div class="alert-banner">
          <svg viewBox="0 0 24 24" fill="none"><path d="M12 3 2 20h20L12 3Z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M12 10v4M12 16.5v.1" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
          <div><h3>${alerts} alert${alerts === 1 ? "" : "s"} returned across all screenings</h3>
          <p>${m.escalated || 0} escalated · ${m.false_positives_closed || 0} closed as false positive · review pending items in Case Management</p></div>
          <button class="btn" data-goto-cases>Review Cases</button>
        </div>`
      : "";

    $("#analyticsBody").innerHTML = banner + statCards;
    // lives beside the activity console (static markup) so the two share one row instead of stacking with a full-width gap
    $("#riskDistBody").innerHTML = distRows;
    $("#riskDistPanel").hidden = false;
    const go = $("[data-goto-cases]");
    if (go) go.addEventListener("click", () => switchView("cases"));
  }

  // company access control for the master administrator: review pending coworkers, Accept/Decline in place
  async function refreshPendingCount() {
    if (!API || !API.isAuthenticated() || !API.isAdmin()) return;
    try {
      const { items } = await API.adminPending();
      const n = (items || []).length;
      const badge = $("#pendingCount");
      badge.textContent = n;
      badge.hidden = n === 0;
    } catch (_) { /* non-critical */ }
  }

  async function loadAdmin() {
    const body = $("#adminBody");
    body.innerHTML = `<div class="admin-grid">
      <div class="skeleton sk-line" style="width:40%"></div>
      <div class="skeleton sk-row"></div><div class="skeleton sk-row"></div></div>`;
    if (!requireApi()) {
      body.innerHTML = `<div class="empty-state"><p>Sign in as an administrator to manage access.</p></div>`;
      return;
    }
    try {
      const [company, pending, members] = await Promise.all([
        API.adminCompany(), API.adminPending(), API.adminMembers(),
      ]);
      renderAdmin(company, pending.items || [], members.items || []);
    } catch (e) {
      const msg = e.status === 403
        ? "Administrator access required. Only your company's master admin can open this terminal."
        : escapeHtml(e.message);
      body.innerHTML = `<div class="empty-state"><p>${msg}</p></div>`;
    }
  }

  function memberRow(u, { pending }) {
    const initials = (u.display_name || u.email).split(/\s+/).map((p) => p[0]).slice(0, 2).join("").toUpperCase();
    const roleBadge = u.role === "admin"
      ? `<span class="role-badge admin">Admin</span>`
      : `<span class="role-badge">Analyst</span>`;
    const stateBadge = {
      active: `<span class="status st-cleared">Active</span>`,
      pending: `<span class="status st-review">Pending</span>`,
      declined: `<span class="status st-blocked">Declined</span>`,
    }[u.status] || "";
    const actions = pending
      ? `<div class="admin-actions">
           <button class="btn btn-ok btn-sm" data-approve="${u.id}">Accept</button>
           <button class="btn btn-danger btn-sm" data-decline="${u.id}">Decline</button>
         </div>`
      : `<div class="admin-actions">${roleBadge}${stateBadge}</div>`;
    return `<div class="member-row" data-uid="${u.id}">
      <div class="member-id">
        <div class="avatar sm">${escapeHtml(initials)}</div>
        <div class="member-meta">
          <strong>${escapeHtml(u.display_name || "—")}</strong>
          <span>${escapeHtml(u.email)}</span>
        </div>
      </div>
      ${actions}
    </div>`;
  }

  function renderAdmin(company, pending, members) {
    const active = members.filter((m) => m.status !== "pending" && m.status !== "declined");
    const pendingBlock = pending.length
      ? `<div class="member-list" id="pendingList">${pending.map((u) => memberRow(u, { pending: true })).join("")}</div>`
      : `<div class="empty-state small"><p>No coworkers awaiting approval.</p></div>`;

    $("#adminBody").innerHTML = `
      <div class="admin-company-card">
        <div>
          <p class="config-label">Company Workspace</p>
          <h2 class="admin-company-name">${escapeHtml(company.name)}</h2>
          <p class="hint">Share this join code with coworkers so they can request access.</p>
        </div>
        <div class="join-code">
          <span class="join-code-label">Join code</span>
          <div class="join-code-value">
            <code id="joinCode">${escapeHtml(company.code)}</code>
            <button class="btn btn-sm" data-copy-code title="Copy code">Copy</button>
          </div>
          <div class="join-code-stats">
            <span><strong>${company.member_count}</strong> active</span>
            <span><strong>${company.pending_count}</strong> pending</span>
          </div>
        </div>
      </div>

      <div class="panel">
        <h3>Pending Access Requests <span class="count-inline">${pending.length}</span></h3>
        ${pendingBlock}
      </div>

      <div class="panel">
        <h3>Team Members <span class="count-inline">${active.length}</span></h3>
        <div class="member-list">${active.map((u) => memberRow(u, { pending: false })).join("")}</div>
      </div>`;

    wireAdminActions();
  }

  function wireAdminActions() {
    const el = $("#adminBody");
    const copy = $("[data-copy-code]", el);
    if (copy) copy.addEventListener("click", () => {
      const code = $("#joinCode").textContent;
      navigator.clipboard?.writeText(code).then(
        () => toast("Join code copied.", "ok"),
        () => toast("Copy failed — code is " + code, "err")
      );
    });
    $$("[data-approve]", el).forEach((b) =>
      b.addEventListener("click", () => decideUser(b, b.dataset.approve, "approve")));
    $$("[data-decline]", el).forEach((b) =>
      b.addEventListener("click", () => decideUser(b, b.dataset.decline, "decline")));
  }

  async function decideUser(btn, id, action) {
    const row = btn.closest(".member-row");
    row.querySelectorAll("button").forEach((b) => (b.disabled = true));
    btn.innerHTML = '<span class="spinner"></span>';
    try {
      const res = action === "approve" ? await API.approveUser(id) : await API.declineUser(id);
      row.style.transition = "opacity .3s, transform .3s";
      row.style.opacity = "0";
      row.style.transform = "translateX(12px)";
      const name = (res.user && res.user.display_name) || "User";
      toast(action === "approve" ? `${name} approved — access granted.` : `${name} declined.`,
            action === "approve" ? "ok" : "err");
      logActivity(action === "approve"
        ? `Admin ${currentUserName()} approved user registration for ${res.user.email}`
        : `Admin ${currentUserName()} declined access for ${res.user.email}`);
      setTimeout(() => { loadAdmin(); refreshPendingCount(); }, 320);
    } catch (e) {
      toast(e.message, "err");
      row.querySelectorAll("button").forEach((b) => (b.disabled = false));
      btn.textContent = action === "approve" ? "Accept" : "Decline";
    }
  }

  function currentUserName() {
    const u = API && API.getUser && API.getUser();
    return (u && u.name) || "Administrator";
  }

  /* Gatekeeping: a not-yet-approved session must never reach the console.
     Bounce it back to the auth page, which shows the locked greeting. */
  function enforceAccess() {
    // auth-guard.js (loaded in <head>) already redirects unauthenticated visitors
    // before this script runs; this is a defense-in-depth re-check, not the primary gate.
    if (!API || !API.isAuthenticated()) {
      window.location.href = "../login_signup_page/login_signup.html";
      return false;
    }
    // System Admins do not participate in screening — send them to their console.
    if (API.isSystemAdmin && API.isSystemAdmin()) {
      window.location.href = "../system_admin_page/system_admin.html";
      return false;
    }
    if (!API.isActive()) {
      window.location.href = "../login_signup_page/login_signup.html";
      return false;
    }
    return true;
  }

  function initTenancy() {
    // Reveal the admin terminal only for the company's master administrator.
    if (API && API.isAdmin && API.isAdmin()) {
      const grp = $("#adminNavGroup");
      if (grp) grp.hidden = false;
      refreshPendingCount();
    }
    // brand subtitle stays "SCREENING TOOL" — tenant names live in the sidebar footer, not the brand block
  }

  /* Bfcache guard: DOMContentLoaded does NOT re-fire when the browser
     restores this page from back/forward cache (e.g. hitting Back right
     after logging out), so a stale authenticated DOM would otherwise sit
     there indefinitely with no re-check against the now-cleared session. */
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) enforceAccess();
  });

  document.addEventListener("DOMContentLoaded", () => {
    if (!enforceAccess()) return;

    $$("[data-country]").forEach((el) => mountCountry(el, el.dataset.country));
    $$("[data-dob]").forEach((el) => mountDob(el, el.dataset.dob));

    initShell();
    initNav();
    initTabs();
    initConfigControls(document);
    initLiveClear();
    initIndividualForm();
    initCorporateForm();
    initBatchForm();
    initCaseFilters();
    initDashboardFilters();
    initTenancy();

    refreshCaseCount();
    startActivityStream();

    // Operations opens on the main Dashboard by default.
    switchView("analytics");
  });
})();
