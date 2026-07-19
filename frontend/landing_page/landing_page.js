// ── Hamburger toggle ──
const hamburger = document.getElementById('hamburger');
const mobileMenu = document.getElementById('mobileMenu');

hamburger.addEventListener('click', () => {
  const open = mobileMenu.classList.toggle('open');
  hamburger.classList.toggle('open', open);
  hamburger.setAttribute('aria-expanded', open);
});

// Close on outside click
document.addEventListener('click', (e) => {
  if (!hamburger.contains(e.target) && !mobileMenu.contains(e.target)) {
    mobileMenu.classList.remove('open');
    hamburger.classList.remove('open');
    hamburger.setAttribute('aria-expanded', 'false');
  }
});

// ── Wave canvas animation ──
(function () {
  const canvas = document.getElementById('waveCanvas');
  const ctx = canvas.getContext('2d');
  let w, h, animId;
  let t = 0;

  function resize() {
    w = canvas.width = canvas.offsetWidth;
    h = canvas.height = canvas.offsetHeight;
  }

  window.addEventListener('resize', resize);
  resize();

  function wave(yBase, amp, freq, phase, alpha) {
    ctx.beginPath();
    for (let x = 0; x <= w; x += 3) {
      const y = yBase
        + Math.sin((x / w) * freq + phase + t * 0.6) * amp
        + Math.sin((x / w) * freq * 1.7 + phase * 1.3 + t * 0.4) * (amp * 0.4);
      x === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
    }
    ctx.strokeStyle = `rgba(255,255,255,${alpha})`;
    ctx.lineWidth = 1.4;
    ctx.stroke();
  }

  function draw() {
    ctx.clearRect(0, 0, w, h);
    t += 0.012;

    const bands = 28;
    for (let i = 0; i < bands; i++) {
      const progress = i / bands;
      const yBase = h * (0.15 + progress * 0.72);
      const amp = 28 + Math.sin(progress * Math.PI) * 55;
      const freq = 2.5 + progress * 2.2;
      const phase = progress * 4.2;
      const alpha = 0.09 + Math.sin(progress * Math.PI) * 0.3;
      wave(yBase, amp, freq, phase, alpha);
    }

    animId = requestAnimationFrame(draw);
  }

  draw();

  // Pause when not visible
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      cancelAnimationFrame(animId);
    } else {
      t += 0.001; // small nudge so it doesn't freeze
      draw();
    }
  });
})();

// ── Scroll fade-in ──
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