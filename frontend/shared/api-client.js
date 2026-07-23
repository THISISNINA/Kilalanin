// Stores no screening data or matching logic - only sends the analyst's inputs to the backend and renders whatever it returns.
(function (global) {
  "use strict";

  // Base URL: explicit window.KILALA_API_BASE wins; local dev server (:5500) / file:// talks to the dev API on :8000; otherwise same-origin, since production serves this UI from the API host (no CORS, no domain to hardcode).
  function resolveBase() {
    if (global.KILALA_API_BASE != null) return global.KILALA_API_BASE;
    const loc = global.location || {};
    if (loc.port === "5500" || loc.protocol === "file:") return "http://localhost:8000";
    return ""; // same origin
  }
  const BASE = resolveBase();
  const TOKEN_KEY = "kilalanin.token";
  const USER_KEY = "kilalanin.user";

  // Demo sessions live in sessionStorage (per-tab, gone when the tab closes) so an abandoned tab can never resume a stale demo workspace; regular accounts use localStorage so "keep me logged in" behaves as before.
  function getToken() {
    return sessionStorage.getItem(TOKEN_KEY) || localStorage.getItem(TOKEN_KEY);
  }
  function setSession(token, user, { ephemeral = false } = {}) {
    clearSession(); // never leave a copy behind in the other store
    const store = ephemeral ? sessionStorage : localStorage;
    if (token) store.setItem(TOKEN_KEY, token);
    if (user) store.setItem(USER_KEY, JSON.stringify(user));
  }
  // These hold tenant-scoped compliance data cached client-side, so they're cleared on logout too (unlike "kilalanin.theme", a device preference that survives).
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

  // `detail` may be a plain string, a structured object (batch guardrails return {error, message, limit_rows}), or a 422 validation array - without this it renders to the analyst as "[object Object]".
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

  // Throws an Error with .status and .detail on failure so callers can drive their error UI.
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

    _storeSession(res) {
      setSession(res.token, {
        email: res.email, name: res.display_name, role: res.role,
        status: res.status, company_id: res.company_id,
        company_name: res.company_name, company_code: res.company_code || null,
        company_status: res.company_status || null,
        is_system_admin: !!res.is_system_admin,
        demo: !!res.demo,
        demo_unlimited: !!res.demo_unlimited,
      }, { ephemeral: !!res.demo });
      return res;
    },
    // Whether this deployment runs in demo mode, plus the credentials to show on the login page (served from the server's environment).
    demoConfig: () => request("/v1/auth/demo", { auth: false }),
    isDemo() {
      const u = getUser();
      return !!u && u.demo === true;
    },
    // True only for a session the backend flagged uncapped at login; never derivable client-side.
    isDemoUnlimited() {
      const u = getUser();
      return !!u && u.demo === true && u.demo_unlimited === true;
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
    // Tells the server first (for a demo session this destroys the visitor's whole isolated workspace) before dropping the local token/user; callers should await this before navigating so the server call isn't cancelled by page unload.
    async logout() {
      try {
        await request("/v1/auth/logout", { method: "POST" });
      } catch (_) {
        /* best-effort: local state is cleared regardless */
      } finally {
        clearSession();
      }
    },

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

    adminCompany: () => request("/v1/admin/company"),
    adminMembers: () => request("/v1/admin/members"),
    adminPending: () => request("/v1/admin/pending"),
    approveUser: (id) => request(`/v1/admin/users/${id}/approve`, { method: "POST" }),
    declineUser: (id) => request(`/v1/admin/users/${id}/decline`, { method: "POST" }),

    screen: (payload) => request("/v1/screen", { method: "POST", body: payload }),
    // Queue a screening; returns {task_id}. Pair with awaitTask().
    screenAsync: (payload) => request("/v1/screen/async", { method: "POST", body: payload }),

    // onProgress({detail, percent}) receives the server's actual stage so the HUD reports truth instead of a scripted animation; falls back to the sync endpoint if this deployment predates /v1/screen/async.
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

    getTask: (taskId) => request("/api/v1/tasks/" + encodeURIComponent(taskId)),

    // Resolves with the task's `result`; rejects on error/timeout. Poll cadence follows the server's own `poll_after_ms` hint rather than a fixed interval, since it knows its load better than the client does.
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

    // Large rosters and narrative runs must use this (paired with awaitTask()) rather than batchScreen(), which holds the request open.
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
        // Guardrail rejections (file_too_large / too_many_rows / unreadable_file) arrive as a structured detail; surface the message, keep the code.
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

    setGoogleDisposition: (caseId, disposition, justification, resultUrl, resultTitle) =>
      request(`/v1/cases/${encodeURIComponent(caseId)}/google-disposition`, {
        method: "POST",
        body: {
          disposition,
          justification,
          result_url: resultUrl,
          result_title: resultTitle || null,
        },
      }),
    getGoogleDispositions: (caseId) =>
      request(`/v1/cases/${encodeURIComponent(caseId)}/google-dispositions`),

    addWhitelist: (subjectName, reason, entityId) =>
      request("/v1/whitelist", {
        method: "POST",
        body: { subject_name: subjectName, reason, entity_id: entityId || null },
      }),
    listWhitelist: () => request("/v1/whitelist"),
    removeWhitelist: (id) => request(`/v1/whitelist/${id}`, { method: "DELETE" }),

    listAudit: (limit = 100, resourceId) =>
      request(`/v1/audit?limit=${limit}` + (resourceId ? `&resource_id=${resourceId}` : "")),
    verifyAudit: () => request("/v1/audit/verify"),
    addNote: (resourceId, note) =>
      request("/v1/audit/note", { method: "POST", body: { resource_id: resourceId, note } }),

    scheduleMonitoring: (payload) =>
      request("/v1/monitoring/schedule", { method: "POST", body: payload }),
    listMonitoring: () => request("/v1/monitoring"),

    mediaSubmit: (name, caseId, limit = 8) =>
      request("/v1/media", { method: "POST", body: { name, case_id: caseId || null, limit } }),
    mediaPoll: (jobId) => request("/v1/media/" + encodeURIComponent(jobId)),
    // Calls onProgress(status) as the job transitions queued → running → done; resolves with the classified result.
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

    googleSearch: (name, caseId, limit = 8) =>
      request("/v1/search/google", { method: "POST", body: { name, case_id: caseId || null, limit } }),
    aiSearch: (payload) => request("/v1/search/ai", { method: "POST", body: payload }),

    getActivity: (limit = 25) => request(`/v1/activity?limit=${limit}`),

    setMonitoring: (monId, active) =>
      request(`/v1/monitoring/${encodeURIComponent(monId)}/pause?active=${active ? "true" : "false"}`, { method: "POST" }),

    getAnalytics: (period = "all") => request(`/v1/analytics?period=${encodeURIComponent(period)}`),

    getSettings: () => request("/v1/settings"),
    updateSettings: (patch) => request("/v1/settings", { method: "PATCH", body: patch }),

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
