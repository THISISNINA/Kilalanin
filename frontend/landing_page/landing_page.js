(() => {
  'use strict';

  const hamburger = document.getElementById('hamburger');
  const mobileMenu = document.getElementById('mobileMenu');

  hamburger.addEventListener('click', () => {
    const open = mobileMenu.classList.toggle('open');
    hamburger.classList.toggle('open', open);
    hamburger.setAttribute('aria-expanded', open);
  });

  document.addEventListener('click', (e) => {
    if (!hamburger.contains(e.target) && !mobileMenu.contains(e.target)) {
      mobileMenu.classList.remove('open');
      hamburger.classList.remove('open');
      hamburger.setAttribute('aria-expanded', 'false');
    }
  });

  const fadeEls = document.querySelectorAll('.fade-up');
  const observer = new IntersectionObserver((entries) => {
    entries.forEach(e => {
      if (e.isIntersecting) {
        e.target.classList.add('visible');
        observer.unobserve(e.target);
      }
    });
  }, { threshold: 0.15 });
  fadeEls.forEach(el => observer.observe(el));

  const LOGIN_URL = '../login_signup_page/login_signup.html';
  const goToLogin = () => { window.location.href = LOGIN_URL; };

  ['nav-login', 'mobile-login', 'nav-cta', 'mobile-cta', 'hero-cta', 'demo-access-go']
    .forEach(id => {
      const el = document.getElementById(id);
      el && el.addEventListener('click', goToLogin);
    });

  // If this deployment is running in public demo mode, surface the demo credentials here too so a visitor never has to guess how to get in. Values come from the backend's environment at runtime; nothing is hardcoded in this repository.
  (async () => {
    let cfg;
    try {
      cfg = await KilalaninAPI.demoConfig();
    } catch (_) {
      return; // backend unreachable or an older deployment without this route
    }
    if (!cfg || !cfg.demo_mode) return;

    document.getElementById('demo-email').textContent = cfg.email;
    document.getElementById('demo-password').textContent = cfg.password;
    if (cfg.screen_limit != null) {
      document.getElementById('demo-limit').textContent = cfg.screen_limit;
    }
    document.getElementById('demo-access').hidden = false;

    const heroCta = document.getElementById('hero-cta');
    if (heroCta) heroCta.textContent = 'Try the live demo';
    const navCta = document.getElementById('nav-cta');
    if (navCta) navCta.textContent = 'Try the demo';
    const mobileCta = document.getElementById('mobile-cta');
    if (mobileCta) mobileCta.textContent = 'Try the demo';

    document.querySelectorAll('.demo-access__copy').forEach(btn => {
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
          // Clipboard API unavailable (insecure context, permissions); the value is already shown in plain text for manual copying.
        }
      });
    });
  })();
})();
