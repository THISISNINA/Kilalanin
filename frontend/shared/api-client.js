/**
 * shared/api-client.js
 * Lightweight browser client for the Kilalanin Screening API.
 *
 * The frontend stores NO screening data or matching logic — it only sends the
 * analyst's search terms + configuration to the backend and renders whatever
 * the API returns. Auth token is kept in localStorage and attached as a Bearer
 * header on every request.
 *
 * Configure the API base URL by setting window.KILALA_API_BASE before this
 * script loads, or via the default below.
 */
(function (global) {
  "use strict";

  // API base resolution:
  //   1. explicit window.KILALA_API_BASE wins (set it to a remote API if the
  //      frontend is hosted separately);
  //   2. local static-dev server (port 5500) or file:// → talk to the dev API
  //      on :8000;
  //   3. otherwise → same-origin ("" = relative URLs). In production the
  //      backend serves this UI, so the API is on the same host — no CORS, no
  //      hardcoded domain to edit before deploying.
  function resolveBase() {
    if (global.KILALA_API_BASE != null) return global.KILALA_API_BASE;
    const loc = global.location || {};
    if (loc.port === "5500" || loc.protocol === "file:") return "http://localhost:8000";
    return ""; // same origin
  }
  const BASE = resolveBase();
  const TOKEN_KEY = "kilalanin.token";
  const USER_KEY = "kilalanin.user";

  // Public-demo sessions live in sessionStorage (per-tab, gone when the tab
  // closes) so an abandoned tab can never resume a stale demo workspace — the
  // next visit always starts pristine at the login page. Regular accounts keep
  // using localStorage so "keep me logged in" behaves as before.
  function getToken() {
    return sessionStorage.getItem(TOKEN_KEY) || localStorage.getItem(TOKEN_KEY);
  }
  function setSession(token, user, { ephemeral = false } = {}) {
    clearSession(); // never leave a copy behind in the other store
    const store = ephemeral ? sessionStorage : localStorage;
    if (token) store.setItem(TOKEN_KEY, token);
    if (user) store.setItem(USER_KEY, JSON.stringify(user));
  }
  // Cleared on logout alongside the token/user, since they hold tenant-scoped
  // compliance data (screened subject names, case ids) cached client-side —
  // leaving them behind would let the next session on this browser see the
  // previous analyst's activity. "kilalanin.theme" is a device display
  // preference, not account data, so it survives logout.
  const SESSION_SCOPED_KEYS = [TOKEN_KEY, USER_KEY, "kilalanin.activity", "kilalanin.monitoring.default"];
  function clearSession() {
    SESSION_SCOPED_KEYS.forEach((k) => {
      localStorage.removeItem(k);
      sessionStorage.removeItem(k);
    });
  }
  function getUser() {
    try {
      return JSON.parse(
        sessionStorage.getItem(USER_KEY) || localStorage.getItem(USER_KEY) || "null"
      );
    } catch (_) {
      return null;
    }
  }

  /**
   * Pull a human-readable message out of a FastAPI error body.
   *
   * `detail` may be a plain string, a structured object (the batch guardrails
   * return {error, message, limit_rows} so the UI can act on the code as well as
   * show the text), or a 422 validation array. Without this, a structured detail
   * renders to the analyst as "[object Object]".
   */
  function errorMessage(data, status) {
    const d = data && data.detail;
    if (typeof d === "string") return d;
    if (d && typeof d === "object") {
      if (typeof d.message === "string") return d.message;
      // 422 from pydantic: [{loc, msg, type}, ...]
      if (Array.isArray(d) && d.length && d[0] && d[0].msg) {
        return d.map((x) => x.msg).join("; ");
      }
    }
    if (data && typeof data.message === "string") return data.message;
    return `Request failed (${status})`;
  }

  /**
   * Core fetch wrapper. Throws an Error with .status and .detail on failure so
   * callers can drive their error UI.
   */
  async function request(path, { method = "GET", body, auth = true } = {}) {
    const headers = { "Content-Type": "application/json" };
    if (auth) {
      const t = getToken();
      if (t) headers["Authorization"] = "Bearer " + t;
    }

    let resp;
    try {
      resp = await fetch(BASE + path, {
        method,
        headers,
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch (networkErr) {
      const e = new Error(
        "Cannot reach the screening API. Is the backend running at " + BASE + "?"
      );
      e.status = 0;
      throw e;
    }

    // Non-JSON responses (e.g. PDF) are handled by dedicated helpers below.
    let data = null;
    const ct = resp.headers.get("content-type") || "";
    if (ct.includes("application/json")) {
      data = await resp.json();
    }

    if (!resp.ok) {
      const e = new Error(errorMessage(data, resp.status));
      e.status = resp.status;
      e.detail = data;
      // Machine-readable guardrail code (e.g. "too_many_rows"), when present.
      e.code = data && data.detail && data.detail.error;
      if (resp.status === 401) clearSession();
      throw e;
    }
    return data;
  }

  const API = {
    base: BASE,
    getToken,
    getUser,
    setSession,
    clearSession,
    isAuthenticated: () => !!getToken(),

    // --- Auth ---
    _storeSession(res) {
      setSession(res.token, {
        email: res.email, name: res.display_name, role: res.role,
        status: res.status, company_id: res.company_id,
        company_name: res.company_name, company_code: res.company_code || null,
        company_status: res.company_status || null,
        is_system_admin: !!res.is_system_admin,
        demo: !!res.demo,
      }, { ephemeral: !!res.demo });
      return res;
    },
    /** Public: whether this deployment runs in demo mode (+ the credentials to
     *  display on the login page — served from the server's environment). */
    demoConfig: () => request("/v1/auth/demo", { auth: false }),
    isDemo() {
      const u = getUser();
      return !!u && u.demo === true;
    },
    async signup(payload) {
      const res = await request("/v1/auth/signup", { method: "POST", body: payload, auth: false });
      return this._storeSession(res);
    },
    async login(email, password) {
      const res = await request("/v1/auth/login", { method: "POST", body: { email, password }, auth: false });
      return this._storeSession(res);
    },
    /** Refresh the live session (upgrades a freshly-approved analyst). */
    async refreshMe() {
      const res = await request("/v1/auth/me");
      return this._storeSession(res);
    },
    isActive() {
      const u = getUser();
      return !!u && u.status === "active";
    },
    isAdmin() {
      const u = getUser();
      return !!u && u.role === "admin";
    },
    isSystemAdmin() {
      const u = getUser();
      return !!u && u.is_system_admin === true;
    },
    /** Complete an invited Company Admin account from an activation link. */
    async activate(token, password) {
      const res = await request("/v1/auth/activate", {
        method: "POST", body: { token, password }, auth: false,
      });
      return this._storeSession(res);
    },
    /**
     * End the session. Tells the server first — for a demo session that
     * destroys the visitor's entire isolated workspace, resetting the app to
     * pristine seeds — then drops the locally stored token/user either way.
     * Returns a promise; callers should await (or .finally) before navigating
     * so the server call isn't cancelled by the page unload.
     */
    async logout() {
      try {
        await request("/v1/auth/logout", { method: "POST" });
      } catch (_) {
        /* best-effort: local state is cleared regardless */
      } finally {
        clearSession();
      }
    },

    // --- Platform System (Super) Admin control plane ---
    requestCompanyAccess: (payload) =>
      request("/api/v1/system/companies/request", { method: "POST", body: payload, auth: false }),
    sysRequests: (status) =>
      request("/api/v1/system/companies/requests" + (status ? `?status=${encodeURIComponent(status)}` : "")),
    sysApprove: (requestId) =>
      request(`/api/v1/system/companies/approve/${requestId}`, { method: "POST" }),
    sysReject: (requestId) =>
      request(`/api/v1/system/companies/reject/${requestId}`, { method: "POST" }),
    sysCompanies: () => request("/api/v1/system/companies"),
    sysToggleCompany: (companyId, status) =>
      request(`/api/v1/system/companies/${encodeURIComponent(companyId)}/toggle-status`, {
        method: "POST", body: status ? { status } : {},
      }),
    sysMetrics: () => request("/api/v1/system/metrics"),

    // --- Company administration (admin only) ---
    adminCompany: () => request("/v1/admin/company"),
    adminMembers: () => request("/v1/admin/members"),
    adminPending: () => request("/v1/admin/pending"),
    approveUser: (id) => request(`/v1/admin/users/${id}/approve`, { method: "POST" }),
    declineUser: (id) => request(`/v1/admin/users/${id}/decline`, { method: "POST" }),

    // --- Screening ---
    screen: (payload) => request("/v1/screen", { method: "POST", body: payload }),
    /** Queue a screening; returns {task_id}. Pair with awaitTask(). */
    screenAsync: (payload) => request("/v1/screen/async", { method: "POST", body: payload }),

    /**
     * Run a screening as a background task, streaming real progress.
     *
     * onProgress({detail, percent}) receives the server's actual stage — what
     * the engine is doing right now — so the HUD reports truth instead of a
     * scripted animation. Falls back to the synchronous endpoint if this
     * deployment predates /v1/screen/async.
     */
    async screenLive(payload, { onProgress } = {}) {
      let taskId;
      try {
        ({ task_id: taskId } = await this.screenAsync(payload));
      } catch (e) {
        if (e.status === 404 || e.status === 405) return this.screen(payload);
        throw e;
      }
      return this.awaitTask(taskId, {
        onProgress: (t) => onProgress && onProgress(t),
      });
    },
    batchScreen: (records, withNarratives = false) =>
      request("/v1/screen/batch", {
        method: "POST",
        body: { records, with_narratives: withNarratives },
      }),

    // --- Background tasks ---
    /** Poll a single task's status. */
    getTask: (taskId) => request("/api/v1/tasks/" + encodeURIComponent(taskId)),

    /**
     * Poll a task until it reaches a terminal state.
     *
     * onProgress({status, detail, percent}) fires on every tick so a caller can
     * drive a live HUD from real server-reported stages rather than a cosmetic
     * timer. Resolves with the task's `result`; rejects on error/timeout.
     *
     * The server suggests its own poll cadence via `poll_after_ms` — it knows
     * its load better than the client does.
     */
    async awaitTask(taskId, { onProgress, intervalMs = 1200, timeoutMs = 600000 } = {}) {
      const started = Date.now();
      let wait = intervalMs;
      for (;;) {
        const t = await this.getTask(taskId);
        if (onProgress) onProgress(t);
        if (t.status === "done") return t.result;
        if (t.status === "error") {
          const e = new Error(t.error || "The task failed.");
          e.taskId = taskId;
          throw e;
        }
        if (Date.now() - started > timeoutMs) {
          const e = new Error("Timed out waiting for the task to finish.");
          e.taskId = taskId;
          throw e;
        }
        if (t.poll_after_ms) wait = t.poll_after_ms;
        await new Promise((r) => setTimeout(r, wait));
      }
    },

    /**
     * Submit a roster for background screening. Returns {task_id, total}; pair
     * with awaitTask() for progress. Large rosters and narrative runs must use
     * this rather than batchScreen(), which holds the request open.
     */
    batchScreenAsync: (records, withNarratives = false) =>
      request("/v1/screen/batch/async", {
        method: "POST",
        body: { records, with_narratives: withNarratives },
      }),
    /** Upload a CSV / XLSX / XLS roster; the backend parses it into records. */
    async uploadBatchFile(file) {
      const fd = new FormData();
      fd.append("file", file);
      const resp = await fetch(BASE + "/v1/screen/batch/parse", {
        method: "POST",
        headers: { Authorization: "Bearer " + getToken() },
        body: fd,
      });
      let data = null;
      try { data = await resp.json(); } catch (_) { /* ignore */ }
      if (!resp.ok) {
        // Guardrail rejections (file_too_large / too_many_rows / unreadable_file)
        // arrive as a structured detail; surface the message, keep the code.
        const e = new Error(errorMessage(data, resp.status));
        e.status = resp.status;
        e.detail = data;
        e.code = data && data.detail && data.detail.error;
        throw e;
      }
      return data; // {records, errors, count, rows_read}
    },
    getCase: (caseId) => request("/v1/screen/" + encodeURIComponent(caseId)),
    listCases: (limit = 50, offset = 0) =>
      request(`/v1/screen?limit=${limit}&offset=${offset}`),
    changeStatus: (caseId, status, note) =>
      request(`/v1/screen/${encodeURIComponent(caseId)}/status`, {
        method: "POST",
        body: { status, note },
      }),

    // --- Analyst workflow ---
    setDisposition: (caseId, disposition, justification, opts = {}) =>
      request(`/v1/cases/${encodeURIComponent(caseId)}/disposition`, {
        method: "POST",
        body: {
          disposition,
          justification,
          match_entity_id: opts.matchEntityId || null,
          whitelist: !!opts.whitelist,
        },
      }),
    escalate: (caseId, justification, officer) =>
      request(`/v1/cases/${encodeURIComponent(caseId)}/escalate`, {
        method: "POST",
        body: { justification, officer: officer || null },
      }),
    getDispositions: (caseId) =>
      request(`/v1/cases/${encodeURIComponent(caseId)}/dispositions`),

    // --- Whitelist (Good Guy) ---
    addWhitelist: (subjectName, reason, entityId) =>
      request("/v1/whitelist", {
        method: "POST",
        body: { subject_name: subjectName, reason, entity_id: entityId || null },
      }),
    listWhitelist: () => request("/v1/whitelist"),
    removeWhitelist: (id) => request(`/v1/whitelist/${id}`, { method: "DELETE" }),

    // --- Audit ---
    listAudit: (limit = 100, resourceId) =>
      request(`/v1/audit?limit=${limit}` + (resourceId ? `&resource_id=${resourceId}` : "")),
    verifyAudit: () => request("/v1/audit/verify"),
    addNote: (resourceId, note) =>
      request("/v1/audit/note", { method: "POST", body: { resource_id: resourceId, note } }),

    // --- Monitoring ---
    scheduleMonitoring: (payload) =>
      request("/v1/monitoring/schedule", { method: "POST", body: payload }),
    listMonitoring: () => request("/v1/monitoring"),

    // --- Adverse media (live, async job) ---
    mediaSubmit: (name, caseId, limit = 8) =>
      request("/v1/media", { method: "POST", body: { name, case_id: caseId || null, limit } }),
    mediaPoll: (jobId) => request("/v1/media/" + encodeURIComponent(jobId)),
    /**
     * Submit a media screen and poll until done. Calls onProgress(status) as it
     * transitions queued → running → done. Resolves with the classified result.
     */
    async mediaScreen(name, caseId, { limit = 8, onProgress, intervalMs = 1500, timeoutMs = 45000 } = {}) {
      const { job_id } = await this.mediaSubmit(name, caseId, limit);
      const started = Date.now();
      // eslint-disable-next-line no-constant-condition
      while (true) {
        await new Promise((r) => setTimeout(r, intervalMs));
        const job = await this.mediaPoll(job_id);
        if (onProgress) onProgress(job); // {status, detail, ...}
        if (job.status === "done") return job;
        if (job.status === "error") throw new Error(job.error || "Media screen failed");
        if (Date.now() - started > timeoutMs) throw new Error("Media screen timed out");
      }
    },

    // --- Open-source intelligence tabs ---
    googleSearch: (name, caseId, limit = 8) =>
      request("/v1/search/google", { method: "POST", body: { name, case_id: caseId || null, limit } }),
    aiSearch: (payload) => request("/v1/search/ai", { method: "POST", body: payload }),

    // --- Live activity feed ---
    getActivity: (limit = 25) => request(`/v1/activity?limit=${limit}`),

    // --- Monitoring toggle (continuous monitoring switch) ---
    setMonitoring: (monId, active) =>
      request(`/v1/monitoring/${encodeURIComponent(monId)}/pause?active=${active ? "true" : "false"}`, { method: "POST" }),

    // --- Analytics ---
    getAnalytics: (period = "all") => request(`/v1/analytics?period=${encodeURIComponent(period)}`),

    // --- Settings ---
    getSettings: () => request("/v1/settings"),
    updateSettings: (patch) => request("/v1/settings", { method: "PATCH", body: patch }),

    // --- Reports ---
    reportUrl: (caseId) => `${BASE}/v1/reports/${encodeURIComponent(caseId)}/pdf`,
    /** Render the four-PDF dossier server-side; returns {folder, zip_name, files:[{name,b64}]}. */
    reportBundle: (caseId, google, ai) =>
      request(`/v1/reports/${encodeURIComponent(caseId)}/bundle`, {
        method: "POST", body: { google: google || {}, ai: ai || {} },
      }),
    async downloadReport(caseId) {
      const resp = await fetch(API.reportUrl(caseId), {
        headers: { Authorization: "Bearer " + getToken() },
      });
      if (!resp.ok) throw new Error("Report generation failed (" + resp.status + ")");
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = caseId + (resp.headers.get("content-type")?.includes("pdf") ? ".pdf" : ".html");
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    },
  };

  global.KilalaninAPI = API;
})(window);
