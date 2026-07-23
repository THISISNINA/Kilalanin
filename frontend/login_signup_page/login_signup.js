(() => {
  'use strict';

  const $ = (sel, ctx = document) => ctx.querySelector(sel);
  const $$ = (sel, ctx = document) => [...ctx.querySelectorAll(sel)];

  const loginForm = $('#login-form');
  const toast      = $('#toast');

  $$('.field__eye').forEach(btn => {
    btn.addEventListener('click', () => {
      const input = document.getElementById(btn.dataset.target);
      const isText = input.type === 'text';
      input.type = isText ? 'password' : 'text';
      btn.setAttribute('aria-label', isText ? 'Show password' : 'Hide password');
      btn.style.color = isText ? '' : 'var(--purple)';
    });
  });

  function setError(inputEl, errEl, msg) {
    if (msg) {
      inputEl.classList.add('is-error');
      errEl.textContent = msg;
    } else {
      inputEl.classList.remove('is-error');
      errEl.textContent = '';
    }
  }

  function clearErrors(form) {
    $$('.field__input', form).forEach(i => i.classList.remove('is-error'));
    $$('.field__error', form).forEach(e => { e.textContent = ''; });
  }

  function validateEmail(val) {
    return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(val.trim());
  }

  function validateLogin() {
    const email = $('#login-email');
    const pwd   = $('#login-password');
    let ok = true;

    if (!email.value.trim()) {
      setError(email, $('#login-email-err'), 'Email is required.'); ok = false;
    } else if (!validateEmail(email.value)) {
      setError(email, $('#login-email-err'), 'Enter a valid email address.'); ok = false;
    } else {
      setError(email, $('#login-email-err'), '');
    }

    if (!pwd.value) {
      setError(pwd, $('#login-password-err'), 'Password is required.'); ok = false;
    } else {
      setError(pwd, $('#login-password-err'), '');
    }

    return ok;
  }

  ['login-email','login-password'].forEach(id => {
    const el = document.getElementById(id);
    el && el.addEventListener('blur', validateLogin);
  });

  let toastTimer;
  function showToast(msg, type = 'default') {
    clearTimeout(toastTimer);
    toast.textContent = msg;
    toast.className = `toast toast--${type} toast--visible`;
    toastTimer = setTimeout(() => {
      toast.classList.remove('toast--visible');
    }, 3200);
  }

  function setLoading(btn, loading) {
    btn.disabled = loading;
    if (loading) {
      btn.dataset.original = btn.textContent;
      btn.textContent = 'Please wait…';
    } else {
      btn.textContent = btn.dataset.original || btn.textContent;
    }
  }

  const pendingScreen = $('#pending-screen');
  let pendingPoll = null;

  function stopPolling() {
    if (pendingPoll) { clearInterval(pendingPoll); pendingPoll = null; }
  }

  function goToDashboard() {
    stopPolling();
    window.location.href = SCREENING_URL;
  }

  function showPending(res) {
    $('.auth-shell').classList.add('is-locked');
    pendingScreen.classList.add('pending-lock--visible');
    pendingScreen.setAttribute('aria-hidden', 'false');
    if (res && res.company_name) $('#pending-company').textContent = res.company_name;
    stopPolling();
    pendingPoll = setInterval(recheckStatus, 6000);
  }

  async function recheckStatus(manual) {
    const txt = $('#pending-status-text');
    if (manual) txt.textContent = 'Checking…';
    try {
      const me = await KilalaninAPI.refreshMe();
      if (me.status === 'active') {
        txt.textContent = 'Approved! Redirecting…';
        showToast('Access granted by your administrator.', 'success');
        setTimeout(goToDashboard, 700);
      } else if (me.status === 'declined') {
        stopPolling();
        txt.textContent = 'Your access request was declined.';
        showToast('Your access request was declined by the administrator.', 'error');
      } else {
        txt.textContent = manual ? 'Still awaiting approval…' : 'Awaiting approval…';
      }
    } catch (err) {
      txt.textContent = 'Awaiting approval…';
    }
  }

  $('#pending-recheck') && $('#pending-recheck').addEventListener('click', () => recheckStatus(true));
  $('#pending-signout') && $('#pending-signout').addEventListener('click', async () => {
    stopPolling();
    await KilalaninAPI.logout();
    window.location.reload();
  });

  const SCREENING_URL = '../dashboard_page/dashboard.html';
  const SYSTEM_URL = '../system_admin_page/system_admin.html';

  function goToSystemAdmin() {
    stopPolling();
    window.location.href = SYSTEM_URL;
  }

  function routeAfterAuth(res) {
    if (res && res.is_system_admin) {
      showToast('Signed in as System Administrator.', 'success');
      setTimeout(goToSystemAdmin, 500);
    } else if (res && res.status === 'active') {
      showToast('Signed in successfully!', 'success');
      setTimeout(goToDashboard, 600);
    } else {
      showPending(res);
    }
  }

  const activateScreen = $('#activate-screen');
  const activateToken = new URLSearchParams(window.location.search).get('activate');
  if (activateToken) {
    $('.auth-shell').classList.add('is-locked');
    activateScreen.classList.add('overlay-lock--visible');
    activateScreen.setAttribute('aria-hidden', 'false');
  }
  $('#activate-form') && $('#activate-form').addEventListener('submit', async e => {
    e.preventDefault();
    const pwd = $('#act-password');
    if (pwd.value.length < 8) {
      setError(pwd, $('#act-password-err'), 'Password must be at least 8 characters.');
      return;
    }
    setError(pwd, $('#act-password-err'), '');
    const btn = e.target.querySelector('[type=submit]');
    setLoading(btn, true);
    try {
      const res = await KilalaninAPI.activate(activateToken, pwd.value);
      showToast('Account activated! Redirecting…', 'success');
      setTimeout(() => (window.location.href = SCREENING_URL), 700);
      void res;
    } catch (err) {
      showToast(err.message || 'Activation failed.', 'error');
    } finally {
      setLoading(btn, false);
    }
  });

  // Ask the backend whether this deployment is the public demo; if so, surface demo credentials (from server env, never hardcoded here).
  (async () => {
    let cfg;
    try {
      cfg = await KilalaninAPI.demoConfig();
    } catch (_) {
      return; // backend unreachable/older, behave as a normal deployment
    }
    if (!cfg || !cfg.demo_mode) return;

    $('#demo-email').textContent = cfg.email;
    $('#demo-password').textContent = cfg.password;
    if (cfg.screen_limit != null) $('#demo-limit').textContent = cfg.screen_limit;
    $('#demo-banner').hidden = false;

    // Pre-fill the credentials so a visitor can just hit "Log in" without hunting for/typing them. The button below stays as a manual re-fill in case the visitor edits the fields; the copy buttons let the values be reused elsewhere.
    $('#login-email').value = cfg.email;
    $('#login-password').value = cfg.password;
    clearErrors(loginForm);

    $('#demo-fill').addEventListener('click', () => {
      $('#login-email').value = cfg.email;
      $('#login-password').value = cfg.password;
      clearErrors(loginForm);
      $('#login-password').focus();
    });

    $$('.demo-banner__copy').forEach(btn => {
      btn.addEventListener('click', async () => {
        const value = document.getElementById(btn.dataset.copy).textContent;
        try {
          await navigator.clipboard.writeText(value);
          const original = btn.textContent;
          btn.textContent = 'Copied';
          btn.classList.add('copied');
          setTimeout(() => {
            btn.textContent = original;
            btn.classList.remove('copied');
          }, 1500);
        } catch (_) {
          // Clipboard API unavailable; the value is already visible for manual copying.
        }
      });
    });
  })();

  // A still-pending session lands back here and shows the lock; a live system-admin session is bounced straight to the platform console.
  if (!activateToken && KilalaninAPI.isAuthenticated()) {
    if (KilalaninAPI.isSystemAdmin()) {
      goToSystemAdmin();
    } else if (!KilalaninAPI.isActive()) {
      const u = KilalaninAPI.getUser();
      showPending({ company_name: u && u.company_name });
      recheckStatus(false);
    }
  }

  loginForm && loginForm.addEventListener('submit', async e => {
    e.preventDefault();
    if (!validateLogin()) return;
    const btn = loginForm.querySelector('[type=submit]');
    setLoading(btn, true);
    try {
      const res = await KilalaninAPI.login($('#login-email').value.trim(), $('#login-password').value);
      routeAfterAuth(res);
    } catch (err) {
      showToast(err.message || 'Login failed.', 'error');
    } finally {
      setLoading(btn, false);
    }
  });

})();
