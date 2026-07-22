// Centralized route guard. Load in <head>, immediately after api-client.js, before
// any other script and before <body> is parsed — that ordering is what makes the
// FOUC-safe hide/reveal below actually block first paint of protected content.
//
// Page classification is set via a data attribute on this script's own tag:
//   data-mode="public"         login/landing — bounces an already-authenticated visitor to their console
//   data-mode="system-admin"   system_admin.html — requires is_system_admin, else -> dashboard
//   (omitted)                  default "protected" — requires a verified session, else -> login
(function () {
  "use strict";

  var root = document.documentElement;
  root.style.display = "none"; // hidden until verify() decides otherwise

  var scriptEl = document.currentScript;
  var mode = (scriptEl && scriptEl.dataset.mode) || "protected";

  var LOGIN_URL = "../login_signup_page/login_signup.html";
  var DASHBOARD_URL = "../dashboard_page/dashboard.html";
  var SYSTEM_ADMIN_URL = "../system_admin_page/system_admin.html";

  function reveal() {
    root.style.display = "";
  }
  function redirect(url) {
    window.location.replace(url);
  }

  function verify() {
    var API = window.KilalaninAPI;
    if (!API) {
      // api-client.js failed to load: fail open on public pages (nothing to protect),
      // fail closed everywhere else (can't verify -> treat as unauthenticated).
      if (mode === "public") reveal();
      else redirect(LOGIN_URL);
      return;
    }

    var hasToken = API.isAuthenticated();

    if (mode === "public") {
      if (!hasToken) { reveal(); return; }
      API.refreshMe()
        .then(function () {
          redirect(API.isSystemAdmin() ? SYSTEM_ADMIN_URL : DASHBOARD_URL);
        })
        .catch(function () {
          API.clearSession();
          reveal();
        });
      return;
    }

    // protected / system-admin: no token -> straight to login, no network round-trip.
    if (!hasToken) { redirect(LOGIN_URL); return; }

    API.refreshMe()
      .then(function () {
        if (mode === "system-admin" && !API.isSystemAdmin()) { redirect(DASHBOARD_URL); return; }
        if (mode !== "system-admin" && API.isSystemAdmin()) { redirect(SYSTEM_ADMIN_URL); return; }
        reveal();
      })
      .catch(function () {
        API.clearSession();
        redirect(LOGIN_URL);
      });
  }

  verify();

  // Bfcache guard: back/forward navigation can restore this page (DOM already revealed)
  // straight from memory without re-running the script, e.g. hitting Back right after
  // logging out. Re-hide and re-verify whenever that happens.
  window.addEventListener("pageshow", function (e) {
    if (e.persisted) {
      root.style.display = "none";
      verify();
    }
  });
})();
