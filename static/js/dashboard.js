/* Admin dashboard charts (Chart.js). Colours follow the light/dark theme. */
(function () {
  'use strict';
  const dataEl = document.getElementById('chart-data');
  if (!dataEl) return;
  const D = JSON.parse(dataEl.textContent);
  const boxes = document.querySelectorAll('.chart-box');

  if (typeof Chart === 'undefined') {           // CDN blocked / offline
    boxes.forEach((b) => {
      b.innerHTML = '<div class="empty"><h3>Charts need an internet connection</h3><p class="small">Chart.js could not be loaded.</p></div>';
    });
    return;
  }

  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const PALETTE = ['#6366f1', '#14b8a6', '#f59e0b', '#ec4899', '#22c55e', '#0ea5e9', '#a855f7', '#f97316', '#84cc16'];
  let charts = [];

  function build() {
    charts.forEach((c) => c.destroy());
    charts = [];
    const text = css('--muted'), grid = css('--border'), surface = css('--surface');
    Chart.defaults.font.family = "'Poppins', system-ui, sans-serif";
    Chart.defaults.color = text;
    const noData = (labels) => !labels || labels.length === 0;

    // 1. Issued vs returned per month
    const c1 = document.getElementById('chart-months');
    if (c1) {
      const ctx = c1.getContext('2d');
      const g1 = ctx.createLinearGradient(0, 0, 0, 280);
      g1.addColorStop(0, 'rgba(99,102,241,.35)'); g1.addColorStop(1, 'rgba(99,102,241,0)');
      const g2 = ctx.createLinearGradient(0, 0, 0, 280);
      g2.addColorStop(0, 'rgba(20,184,166,.30)'); g2.addColorStop(1, 'rgba(20,184,166,0)');
      charts.push(new Chart(c1, {
        type: 'line',
        data: {
          labels: D.months,
          datasets: [
            { label: 'Issued', data: D.issued, borderColor: '#6366f1', backgroundColor: g1, fill: true, tension: .38, borderWidth: 3, pointRadius: 4, pointBackgroundColor: surface, pointBorderWidth: 2 },
            { label: 'Returned', data: D.returned, borderColor: '#14b8a6', backgroundColor: g2, fill: true, tension: .38, borderWidth: 3, pointRadius: 4, pointBackgroundColor: surface, pointBorderWidth: 2 }
          ]
        },
        options: {
          responsive: true, maintainAspectRatio: false, interaction: { mode: 'index', intersect: false },
          plugins: { legend: { position: 'bottom', labels: { usePointStyle: true, boxWidth: 8 } } },
          scales: { x: { grid: { display: false } }, y: { beginAtZero: true, ticks: { precision: 0 }, grid: { color: grid } } }
        }
      }));
    }

    // 2. Books by category
    const c2 = document.getElementById('chart-categories');
    if (c2 && !noData(D.cat_labels)) {
      charts.push(new Chart(c2, {
        type: 'doughnut',
        data: { labels: D.cat_labels, datasets: [{ data: D.cat_values, backgroundColor: PALETTE, borderColor: surface, borderWidth: 3, hoverOffset: 8 }] },
        options: { responsive: true, maintainAspectRatio: false, cutout: '64%', plugins: { legend: { position: 'bottom', labels: { usePointStyle: true, boxWidth: 8, padding: 12 } } } }
      }));
    }

    // 3. Most borrowed
    const c3 = document.getElementById('chart-top');
    if (c3 && !noData(D.top_labels)) {
      charts.push(new Chart(c3, {
        type: 'bar',
        data: { labels: D.top_labels, datasets: [{ label: 'Times borrowed', data: D.top_values, backgroundColor: PALETTE, borderRadius: 8, borderSkipped: false, maxBarThickness: 26 }] },
        options: {
          indexAxis: 'y', responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },
          scales: { x: { beginAtZero: true, ticks: { precision: 0 }, grid: { color: grid } }, y: { grid: { display: false } } }
        }
      }));
    }

    // ── Analytics section ────────────────────────────────────────────────────
    const bar = (id, labels, values, color, label) => {
      const el = document.getElementById(id);
      if (!el) return;
      if (!values || !values.some((v) => v > 0)) {
        el.parentElement.innerHTML = '<div class="empty"><p class="small">Not enough data yet.</p></div>';
        return;
      }
      charts.push(new Chart(el, {
        type: 'bar',
        data: { labels, datasets: [{ label, data: values, backgroundColor: color, borderRadius: 8, borderSkipped: false, maxBarThickness: 34 }] },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },
          scales: { x: { grid: { display: false } }, y: { beginAtZero: true, ticks: { precision: 0 }, grid: { color: grid } } } }
      }));
    };
    const ring = (id, labels, values) => {
      const el = document.getElementById(id);
      if (!el) return;
      if (!values || !values.some((v) => v > 0)) {
        el.parentElement.innerHTML = '<div class="empty"><p class="small">Not enough data yet.</p></div>';
        return;
      }
      charts.push(new Chart(el, {
        type: 'doughnut',
        data: { labels, datasets: [{ data: values, backgroundColor: PALETTE, borderColor: surface, borderWidth: 3, hoverOffset: 8 }] },
        options: { responsive: true, maintainAspectRatio: false, cutout: '62%', plugins: { legend: { position: 'bottom', labels: { usePointStyle: true, boxWidth: 8, padding: 10 } } } }
      }));
    };
    if (D.weekday) bar('chart-weekday', D.weekday.labels, D.weekday.values, '#6366f1', 'Loans issued');
    if (D.ageing) bar('chart-ageing', D.ageing.labels, D.ageing.values, ['#f59e0b', '#f97316', '#ef4444', '#b91c1c'], 'Overdue books');
    bar('chart-fines', D.fines_labels, D.fines_values, '#14b8a6', 'Fines (₹)');
    if (D.demand) ring('chart-demand', D.demand.labels, D.demand.values);
    if (D.renew_split) ring('chart-renew', D.renew_split.labels, D.renew_split.values);
  }

  build();
  document.addEventListener('themechange', () => setTimeout(build, 30));
})();
