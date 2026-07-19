/* ─────────────────────────────────────────
   Kilalanin Auth – login_signup.js
───────────────────────────────────────── */

(() => {
  'use strict';

  /* ── Helpers ── */
  const $ = (sel, ctx = document) => ctx.querySelector(sel);
  const $$ = (sel, ctx = document) => [...ctx.querySelectorAll(sel)];

  /* ── Elements ── */
  const tabLogin  = $('#tab-login');
  const tabSignup = $('#tab-signup');
  const indicator = $('.auth-tabs__indicator');
  const panelLogin  = $('#panel-login');
  const panelSignup = $('#panel-signup');
  const loginForm   = $('#login-form');
  const signupForm  = $('#signup-form');
  const toast       = $('#toast');

  /* ────────────────────────────────────────
     TAB SWITCHING
  ──────────────────────────────────────── */
  function positionIndicator(activeBtn) {
    if (!activeBtn || !indicator) return;
    indicator.style.width  = activeBtn.offsetWidth + 'px';
    indicator.style.transform = `translateX(${activeBtn.offsetLeft - activeBtn.parentElement.children[0].offsetLeft}px)`;
  }

  // Public demo mode (set once the backend confirms it): sign-ups are disabled
  // and any attempt is bounced back to the login tab with an explanatory toast.
  let demoMode = false;

  function switchTab(to) {
    if (to === 'signup' && demoMode) {
      showToast('Sign-ups are disabled in this public demo — log in with the demo credentials below.', 'error');
      to = 'login';
    }
    const isLogin = to === 'login';

    tabLogin.classList.toggle('auth-tabs__btn--active', isLogin);
    tabSignup.classList.toggle('auth-tabs__btn--active', !isLogin);
    tabLogin.setAttribute('aria-selected', String(isLogin));
    tabSignup.setAttribute('aria-selected', String(!isLogin));

    panelLogin.classList.toggle('auth-form--hidden', !isLogin);
    panelSignup.classList.toggle('auth-form--hidden', isLogin);

    positionIndicator(isLogin ? tabLogin : tabSignup);

    // Reset forms & errors on switch
    clearErrors(loginForm);
    clearErrors(signupForm);
  }

  // Robust indicator initialization 
  function initIndicator() {
    const active = tabLogin.getAttribute('aria-selected') === 'true' ? tabLogin : tabSignup;
    positionIndicator(active);
  }

  // Run as soon as DOM layout structures are ready
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initIndicator);
  } else {
    initIndicator();
  }

  // Re-align slider tracking on window resize
  window.addEventListener('resize', initIndicator);

  tabLogin.addEventListener('click',  () => switchTab('login'));
  tabSignup.addEventListener('click', () => switchTab('signup'));

  // Switch via inline link buttons ("Sign up free" / "Log in")
  $$('.link-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      switchTab(btn.dataset.switch);
    });
  });

  /* ────────────────────────────────────────
     PASSWORD VISIBILITY TOGGLE
  ──────────────────────────────────────── */
  $$('.field__eye').forEach(btn => {
    btn.addEventListener('click', () => {
      const input = document.getElementById(btn.dataset.target);
      const isText = input.type === 'text';
      input.type = isText ? 'password' : 'text';
      btn.setAttribute('aria-label', isText ? 'Show password' : 'Hide password');
      btn.style.color = isText ? '' : 'var(--purple)';
    });
  });

  /* ────────────────────────────────────────
     PASSWORD STRENGTH METER
  ──────────────────────────────────────── */
  const strengthBar = $('#strength-bar');
  const signupPwd   = $('#signup-password');

  function scorePassword(pwd) {
    let score = 0;
    if (!pwd) return 0;
    if (pwd.length >= 8)  score++;
    if (pwd.length >= 12) score++;
    if (/[A-Z]/.test(pwd) && /[a-z]/.test(pwd)) score++;
    if (/[0-9]/.test(pwd)) score++;
    if (/[^A-Za-z0-9]/.test(pwd)) score++;
    return Math.min(4, score);
  }

  signupPwd && signupPwd.addEventListener('input', () => {
    const score = scorePassword(signupPwd.value);
    strengthBar.className = 'password-strength' + (score ? ` strength-${score}` : '');
  });

  /* ────────────────────────────────────────
     VALIDATION
  ──────────────────────────────────────── */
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

  /* Login Verification */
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

  /* Sign up Verification */
  function validateSignup() {
    const first   = $('#signup-first');
    const last    = $('#signup-last');
    const email   = $('#signup-email');
    const company = $('#signup-company');
    const pwd     = $('#signup-password');
    const terms   = $('#signup-terms');
    let ok = true;

    if (!first.value.trim()) {
      setError(first, $('#signup-first-err'), 'First name is required.'); ok = false;
    } else { setError(first, $('#signup-first-err'), ''); }

    if (!last.value.trim()) {
      setError(last, $('#signup-last-err'), 'Last name is required.'); ok = false;
    } else { setError(last, $('#signup-last-err'), ''); }

    if (!email.value.trim()) {
      setError(email, $('#signup-email-err'), 'Email is required.'); ok = false;
    } else if (!validateEmail(email.value)) {
      setError(email, $('#signup-email-err'), 'Enter a valid email address.'); ok = false;
    } else { setError(email, $('#signup-email-err'), ''); }

    if (!company.value.trim()) {
      setError(company, $('#signup-company-err'), 'Company name is required.'); ok = false;
    } else { setError(company, $('#signup-company-err'), ''); }

    if (!pwd.value) {
      setError(pwd, $('#signup-password-err'), 'Password is required.'); ok = false;
    } else if (pwd.value.length < 8) {
      setError(pwd, $('#signup-password-err'), 'Password must be at least 8 characters.'); ok = false;
    } else if (scorePassword(pwd.value) < 2) {
      setError(pwd, $('#signup-password-err'), 'Password is too weak. Add uppercase, numbers, or symbols.'); ok = false;
    } else { setError(pwd, $('#signup-password-err'), ''); }

    if (!terms.checked) {
      $('#signup-terms-err').textContent = 'You must accept the terms to continue.'; ok = false;
    } else { $('#signup-terms-err').textContent = ''; }

    return ok;
  }

  /* Live validation on blur */
  ['login-email','login-password'].forEach(id => {
    const el = document.getElementById(id);
    el && el.addEventListener('blur', validateLogin);
  });
  ['signup-first','signup-last','signup-email','signup-company','signup-password'].forEach(id => {
    const el = document.getElementById(id);
    el && el.addEventListener('blur', validateSignup);
  });

  /* ────────────────────────────────────────
     TOAST
  ──────────────────────────────────────── */
  let toastTimer;
  function showToast(msg, type = 'default') {
    clearTimeout(toastTimer);
    toast.textContent = msg;
    toast.className = `toast toast--${type} toast--visible`;
    toastTimer = setTimeout(() => {
      toast.classList.remove('toast--visible');
    }, 3200);
  }

  /* ────────────────────────────────────────
     LOADING STATE
  ──────────────────────────────────────── */
  function setLoading(btn, loading) {
    btn.disabled = loading;
    if (loading) {
      btn.dataset.original = btn.textContent;
      btn.textContent = 'Please wait…';
    } else {
      btn.textContent = btn.dataset.original || btn.textContent;
    }
  }

  /* ────────────────────────────────────────
     PENDING-APPROVAL LOCK SCREEN
  ──────────────────────────────────────── */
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
    // Reveal the locked greeting and quietly poll for approval.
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

  /* ────────────────────────────────────────
     FORM SUBMISSION
  ──────────────────────────────────────── */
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

  /* ── Request company access ── */
  const requestScreen = $('#request-screen');
  function showRequest() {
    $('.auth-shell').classList.add('is-locked');
    requestScreen.classList.add('overlay-lock--visible');
    requestScreen.setAttribute('aria-hidden', 'false');
  }
  function hideRequest() {
    requestScreen.classList.remove('overlay-lock--visible');
    requestScreen.setAttribute('aria-hidden', 'true');
    $('.auth-shell').classList.remove('is-locked');
  }
  $('#open-request') && $('#open-request').addEventListener('click', showRequest);
  $('#request-cancel') && $('#request-cancel').addEventListener('click', hideRequest);
  $('#request-back') && $('#request-back').addEventListener('click', () => window.location.reload());

  $('#request-form') && $('#request-form').addEventListener('submit', async e => {
    e.preventDefault();
    const name = $('#req-name');
    const email = $('#req-email');
    let ok = true;
    if (!name.value.trim()) { setError(name, $('#req-name-err'), 'Company name is required.'); ok = false; }
    else setError(name, $('#req-name-err'), '');
    if (!validateEmail(email.value)) { setError(email, $('#req-email-err'), 'Enter a valid email address.'); ok = false; }
    else setError(email, $('#req-email-err'), '');
    if (!ok) return;
    const btn = e.target.querySelector('[type=submit]');
    setLoading(btn, true);
    try {
      await KilalaninAPI.requestCompanyAccess({
        requested_name: name.value.trim(),
        contact_email: email.value.trim(),
        requested_code: $('#req-code').value.trim() || null,
        note: $('#req-note').value.trim() || null,
      });
      $('#request-form-wrap').hidden = true;
      $('#request-done').hidden = false;
    } catch (err) {
      showToast(err.message || 'Could not submit request.', 'error');
    } finally {
      setLoading(btn, false);
    }
  });

  /* ── Activate an invited Company Admin account (?activate=<token>) ── */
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

  /* ── Public demo mode ──
     Ask the backend whether this deployment is the public demo. If so, surface
     the demo credentials (served from the server's environment — never
     hardcoded here) and remove every sign-up affordance. */
  (async () => {
    let cfg;
    try {
      cfg = await KilalaninAPI.demoConfig();
    } catch (_) {
      return; // backend unreachable/older — behave as a normal deployment
    }
    if (!cfg || !cfg.demo_mode) return;
    demoMode = true;

    // Populate + reveal the credentials card.
    $('#demo-email').textContent = cfg.email;
    $('#demo-password').textContent = cfg.password;
    if (cfg.screen_limit != null) $('#demo-limit').textContent = cfg.screen_limit;
    $('#demo-banner').hidden = false;

    $('#demo-fill').addEventListener('click', () => {
      $('#login-email').value = cfg.email;
      $('#login-password').value = cfg.password;
      clearErrors(loginForm);
      $('#login-password').focus();
    });

    // Remove sign-up affordances: the tab and the "Don't have an account?"
    // switch. Deep links / stray clicks are additionally caught in switchTab().
    tabSignup.style.display = 'none';
    $$('.link-btn[data-switch="signup"]').forEach(btn => {
      const p = btn.closest('.auth-form__switch');
      if (p) p.style.display = 'none';
    });
    switchTab('login');
    initIndicator();
  })();

  // If a still-pending session lands back here, show the lock immediately.
  // A live system-admin session is bounced straight to the platform console.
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

  signupForm && signupForm.addEventListener('submit', async e => {
    e.preventDefault();
    if (!validateSignup()) return;
    const btn = signupForm.querySelector('[type=submit]');
    setLoading(btn, true);
    try {
      const code = $('#signup-code').value.trim();
      const res = await KilalaninAPI.signup({
        first_name: $('#signup-first').value.trim(),
        last_name: $('#signup-last').value.trim(),
        email: $('#signup-email').value.trim(),
        company: $('#signup-company').value.trim(),
        company_code: code || null,
        password: $('#signup-password').value,
      });
      if (res.status === 'active') {
        showToast('Company workspace created! Redirecting…', 'success');
        setTimeout(goToDashboard, 800);
      } else {
        showToast('Request submitted — awaiting admin approval.', 'success');
        showPending(res);
      }
    } catch (err) {
      showToast(err.message || 'Sign up failed.', 'error');
    } finally {
      setLoading(btn, false);
    }
  });

  /* ────────────────────────────────────────
     KEYBOARD ACCESSIBILITY
  ──────────────────────────────────────── */
  [tabLogin, tabSignup].forEach(btn => {
    btn.addEventListener('keydown', e => {
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        const next = btn === tabLogin ? tabSignup : tabLogin;
        next.focus();
        switchTab(next === tabLogin ? 'login' : 'signup');
      }
    });
  });

})();