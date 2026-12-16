/* Global behaviour: theme toggle, mobile sidebar, toast notifications, confirm dialog,
   button loading states, page loading bar, misc helpers. No dependencies. */
(function () {
  'use strict';
  const $ = (s, c = document) => c.querySelector(s);
  const $$ = (s, c = document) => Array.from(c.querySelectorAll(s));

  /* ── Theme ─────────────────────────────────────────────────────────────── */
  function setTheme(t) {
    document.documentElement.setAttribute('data-theme', t);
    try { localStorage.setItem('theme', t); } catch (e) { /* private mode */ }
    document.dispatchEvent(new CustomEvent('themechange', { detail: t }));
  }
  document.addEventListener('click', (e) => {
    if (e.target.closest('[data-theme-toggle]')) {
      setTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark');
    }
  });

  /* ── Mobile sidebar ────────────────────────────────────────────────────── */
  const closeNav = () => document.body.classList.remove('nav-open');
  document.addEventListener('click', (e) => {
    if (e.target.closest('[data-menu-toggle]')) document.body.classList.toggle('nav-open');
    else if (e.target.closest('.sidebar-overlay') || e.target.closest('.sidebar a.nav-item')) closeNav();
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeNav(); });
  window.addEventListener('resize', () => { if (window.innerWidth > 900) closeNav(); });

  /* ── Toasts ────────────────────────────────────────────────────────────── */
  const TOAST_ICONS = {
    success: '<polyline points="20 6 9 17 4 12"/>',
    danger: '<circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/>',
    warning: '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
    info: '<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>'
  };
  const svg = (body, size = 16) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;

  function toastContainer() {
    let c = $('#toast-container');
    if (!c) {
      c = document.createElement('div');
      c.id = 'toast-container';
      c.className = 'toast-container';
      c.setAttribute('aria-live', 'polite');
      document.body.appendChild(c);
    }
    return c;
  }

  window.toast = function (message, type = 'info', duration = 5000) {
    if (!TOAST_ICONS[type]) type = 'info';
    const el = document.createElement('div');
    el.className = 'toast ' + type;
    el.setAttribute('role', type === 'danger' ? 'alert' : 'status');
    el.style.setProperty('--dur', duration + 'ms');
    el.innerHTML = `<div class="t-icon">${svg(TOAST_ICONS[type])}</div><div class="t-body"></div>
      <button class="t-close" type="button" aria-label="Close">${svg('<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>', 14)}</button><div class="t-bar"></div>`;
    $('.t-body', el).textContent = message;         // textContent => no HTML injection
    const remove = () => {
      if (el.classList.contains('hide')) return;
      el.classList.add('hide');
      setTimeout(() => el.remove(), 320);
    };
    $('.t-close', el).addEventListener('click', remove);
    let timer = setTimeout(remove, duration);
    el.addEventListener('mouseenter', () => { clearTimeout(timer); $('.t-bar', el).style.animationPlayState = 'paused'; });
    el.addEventListener('mouseleave', () => { timer = setTimeout(remove, 1800); $('.t-bar', el).style.animationPlayState = 'running'; });
    toastContainer().appendChild(el);
    return el;
  };

  // Flash messages from the server arrive as JSON
  const flashData = $('#flash-data');
  if (flashData) {
    try {
      JSON.parse(flashData.textContent).forEach(([cat, msg], i) => {
        setTimeout(() => window.toast(msg, cat, cat === 'danger' ? 7000 : 5000), i * 180);
      });
    } catch (e) { /* ignore */ }
  }

  /* ── Page loading bar ──────────────────────────────────────────────────── */
  const loader = document.createElement('div');
  loader.id = 'page-loader';
  document.body.appendChild(loader);
  let loaderTimer = null;
  function loaderStart() {
    clearInterval(loaderTimer);
    loader.style.opacity = '1';
    let w = 12;
    loader.style.width = w + '%';
    loaderTimer = setInterval(() => { w += (90 - w) * 0.08; loader.style.width = w + '%'; }, 200);
  }
  function loaderDone() {
    clearInterval(loaderTimer);
    loader.style.width = '100%';
    setTimeout(() => { loader.style.opacity = '0'; setTimeout(() => { loader.style.width = '0'; }, 300); }, 200);
  }
  document.addEventListener('click', (e) => {
    const a = e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    if (a.target === '_blank' || a.hasAttribute('download') || a.hasAttribute('data-no-loader')) return;
    const href = a.getAttribute('href');
    if (!href || href.startsWith('#') || href.startsWith('javascript:') || a.origin !== location.origin) return;
    loaderStart();
  });

  /* ── Confirm dialog (replaces the ugly browser confirm()) ──────────────── */
  let modal;
  function buildModal() {
    modal = document.createElement('div');
    modal.className = 'modal';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.innerHTML = `<div class="modal-box">
      <div class="modal-icon">${svg(TOAST_ICONS.warning, 28)}</div>
      <h3>Are you sure?</h3><p class="modal-text"></p>
      <div class="modal-actions">
        <button type="button" class="btn btn-outline" data-act="cancel">Cancel</button>
        <button type="button" class="btn btn-danger" data-act="ok">Confirm</button>
      </div></div>`;
    document.body.appendChild(modal);
    modal.addEventListener('click', (e) => { if (e.target === modal) closeModal(false); });
  }
  let modalResolve = null;
  function askConfirm(text, okLabel, tone) {
    if (!modal) buildModal();
    $('.modal-text', modal).textContent = text || 'Please confirm this action.';
    const ok = $('[data-act="ok"]', modal);
    ok.textContent = okLabel || 'Confirm';
    ok.className = 'btn ' + (tone === 'primary' ? 'btn-primary' : 'btn-danger');
    modal.classList.add('open');
    setTimeout(() => ok.focus(), 50);
    return new Promise((res) => { modalResolve = res; });
  }
  function closeModal(result) {
    if (!modal) return;
    modal.classList.remove('open');
    if (modalResolve) { modalResolve(result); modalResolve = null; }
  }
  document.addEventListener('click', (e) => {
    const b = e.target.closest('.modal [data-act]');
    if (b) closeModal(b.dataset.act === 'ok');
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && modal && modal.classList.contains('open')) closeModal(false); });

  /* ── Forms: confirm + loading state ────────────────────────────────────── */
  function setLoading(form, on, submitter) {
    const btns = submitter ? [submitter] : $$('button[type="submit"], button:not([type])', form);
    btns.forEach((b) => b.classList.toggle('is-loading', on));
    form.dataset.submitting = on ? '1' : '';
  }
  document.addEventListener('submit', async (e) => {
    const form = e.target;
    if (!(form instanceof HTMLFormElement)) return;
    if (form.dataset.submitting === '1') { e.preventDefault(); return; }   // stop double submits
    const message = form.dataset.confirm;
    if (message && form.dataset.confirmed !== '1') {
      e.preventDefault();
      const submitter = e.submitter;
      const ok = await askConfirm(message, form.dataset.confirmLabel, form.dataset.confirmTone);
      if (ok) {
        form.dataset.confirmed = '1';
        form.requestSubmit(submitter || undefined);
      }
      return;
    }
    form.dataset.confirmed = '';
    if (form.hasAttribute('data-no-loading')) return;
    setLoading(form, true, e.submitter && e.submitter.tagName === 'BUTTON' ? e.submitter : null);
    if ((form.method || 'get').toLowerCase() === 'post' || form.hasAttribute('data-autosubmit-form')) loaderStart();
  });
  // Coming back with the browser Back button must not leave spinners running
  window.addEventListener('pageshow', () => {
    $$('.is-loading').forEach((b) => b.classList.remove('is-loading'));
    $$('form[data-submitting]').forEach((f) => { f.dataset.submitting = ''; f.dataset.confirmed = ''; });
    loaderDone();
  });
  window.addEventListener('load', loaderDone);

  // Selects/inputs with data-autosubmit submit their form when changed
  document.addEventListener('change', (e) => {
    const el = e.target.closest('[data-autosubmit]');
    if (el && el.form) el.form.requestSubmit();
  });

  /* ── Password helpers ──────────────────────────────────────────────────── */
  document.addEventListener('click', (e) => {
    const t = e.target.closest('.toggle-pw');
    if (!t) return;
    const input = t.parentElement.querySelector('input');
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    t.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
    t.style.color = show ? 'var(--primary)' : '';
  });
  $$('[data-pw-meter]').forEach((input) => {
    const bar = $(input.dataset.pwMeter + ' span');
    if (!bar) return;
    input.addEventListener('input', () => {
      const v = input.value;
      let score = 0;
      if (v.length >= 8) score++;
      if (/[a-z]/.test(v) && /[A-Z]/.test(v)) score++;
      if (/\d/.test(v)) score++;
      if (/[^A-Za-z0-9]/.test(v) || v.length >= 12) score++;
      const colors = ['#ef4444', '#f59e0b', '#eab308', '#22c55e', '#16a34a'];
      bar.style.width = (v ? score * 25 : 0) + '%';
      bar.style.background = colors[score] || colors[0];
    });
  });

  /* ── Book covers: hide broken images so the coloured fallback shows ───── */
  document.addEventListener('error', (e) => {
    if (e.target.matches && e.target.matches('img.cover-img')) e.target.style.display = 'none';
  }, true);
  // Open Library returns a tiny 1x1 image for unknown covers - treat as missing
  document.addEventListener('load', (e) => {
    const im = e.target;
    if (im.matches && im.matches('img.cover-img') && im.naturalWidth <= 5) im.style.display = 'none';
  }, true);

  /* ── Time-of-day greeting ──────────────────────────────────────────────── */
  $$('[data-greeting]').forEach((el) => {
    const h = new Date().getHours();
    el.textContent = h < 12 ? 'Good morning' : h < 17 ? 'Good afternoon' : 'Good evening';
  });

  /* ── Count-up animation for numbers ────────────────────────────────────── */
  $$('[data-count]').forEach((el) => {
    const target = parseInt(el.dataset.count, 10);
    if (isNaN(target) || target === 0 || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const prefix = el.dataset.prefix || '';
    const start = performance.now(), dur = 900;
    (function tick(now) {
      const p = Math.min(1, (now - start) / dur);
      el.textContent = prefix + Math.round(target * (1 - Math.pow(1 - p, 3))).toLocaleString('en-IN');
      if (p < 1) requestAnimationFrame(tick);
    })(start);
  });
})();
