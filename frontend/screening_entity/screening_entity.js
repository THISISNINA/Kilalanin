/**
 * screening_company.js
 * Handles UI behaviour for the Kilalanin Screening – Entity/Corporate page.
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
  // Changed selector to target by ID so it doesn't accidentally dump countries into your City field
  const countrySelect = document.getElementById("countryIncorporation");
  if (!countrySelect) return;

  COUNTRIES.forEach(({ code, name }) => {
    const opt = document.createElement("option");
    opt.value = code;
    opt.textContent = name;
    countrySelect.appendChild(opt);
  });
}

/* ─────────────────────────────────────────────
   SIDEBAR TOGGLE (mobile)
───────────────────────────────────────────── */
function initSidebar() {
  const sidebar = document.getElementById("sidebar");
  const overlay = document.getElementById("sidebarOverlay");
  const hamburger = document.getElementById("hamburger");

  if (!hamburger || !sidebar || !overlay) return;

  function open() {
    sidebar.classList.add("open");
    overlay.classList.add("open");
  }
  function close() {
    sidebar.classList.remove("open");
    overlay.classList.remove("open");
  }

  hamburger.addEventListener("click", () =>
    sidebar.classList.contains("open") ? close() : open(),
  );
  overlay.addEventListener("click", close);
}

/* ─────────────────────────────────────────────
   TABS
───────────────────────────────────────────── */
function initTabs() {
  const tabs = document.querySelectorAll(".tab");
  tabs.forEach((tab) => {
    if (tab.tagName === "A") return; // Let links navigate normally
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
   MATCH THRESHOLD SLIDER
───────────────────────────────────────────── */
function initSlider() {
  const slider = document.getElementById("matchThreshold");
  const valueDisplay = document.getElementById("thresholdValue");

  if (!slider || !valueDisplay) return;

  function update() {
    const val = slider.value;
    valueDisplay.textContent = val + "%";
    slider.style.background = `linear-gradient(to right, var(--color-primary) ${val}%, #e5e7eb ${val}%)`;
  }

  slider.addEventListener("input", update);
  update(); // Initial run to set track fill on load
}

/* ─────────────────────────────────────────────
   FORM BUTTON ACTIONS & REFRESH
───────────────────────────────────────────── */
function initFormActions() {
  const form = document.getElementById("screeningForm");
  const clearBtn = document.getElementById("clearFormBtn");
  const refreshBtn = document.getElementById("refreshBtn");

  if (clearBtn && form) {
    clearBtn.addEventListener("click", () => {
      form.reset();
      // Reset slider visual manually since form.reset() updates value but not the linear-gradient style
      initSlider();
    });
  }

  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => {
      window.location.reload();
    });
  }
}

/* ─────────────────────────────────────────────
   MANDATORY INITIALIZATION TRIGGER
───────────────────────────────────────────── */
// This is the missing link that kicks off all your logic when the HTML DOM is fully parsed!
document.addEventListener("DOMContentLoaded", () => {
  populateCountrySelects();
  initSidebar();
  initTabs();
  initWatchlistTags();
  initSlider();
  initFormActions();
});
