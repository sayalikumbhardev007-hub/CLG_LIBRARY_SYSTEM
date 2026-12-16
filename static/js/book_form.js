/* Book form helpers: Google Books lookup (ISBN or title) + live cover preview. */
(function () {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const input = $('#lookup-q'), btn = $('#lookup-btn'), box = $('#lookup-results');
  const coverInput = $('#cover_url'), preview = $('#cover-preview');

  function setField(id, val) {
    const el = document.getElementById(id);
    if (el && val !== undefined && val !== null && val !== '') el.value = val;
  }
  function showPreview() {
    if (!preview) return;
    const url = coverInput.value.trim();
    preview.innerHTML = '';
    if (!url) return;
    const img = new Image();
    img.className = 'cover-img';
    img.alt = 'Cover preview';
    img.referrerPolicy = 'no-referrer';
    img.onerror = () => { preview.innerHTML = '<div class="cover-fallback"><span class="c-title">Image could not be loaded</span></div>'; };
    img.src = url;
    preview.appendChild(img);
  }
  if (coverInput) { coverInput.addEventListener('input', showPreview); showPreview(); }
  if (!input || !btn || !box) return;

  const stripHtml = (s) => { const d = new DOMParser().parseFromString(s || '', 'text/html'); return d.body.textContent || ''; };
  const esc = (s) => String(s || '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function pick(v) {
    const info = v.volumeInfo || {};
    const ids = info.industryIdentifiers || [];
    const isbn = (ids.find((i) => i.type === 'ISBN_13') || ids.find((i) => i.type === 'ISBN_10') || {}).identifier;
    let cover = info.imageLinks && (info.imageLinks.thumbnail || info.imageLinks.smallThumbnail);
    if (cover) cover = cover.replace('http://', 'https://').replace('&edge=curl', '');
    setField('title', info.subtitle && info.title.length < 40 ? info.title + ': ' + info.subtitle : info.title);
    setField('author', (info.authors || []).join(', '));
    setField('category', (info.categories || [])[0]);
    setField('isbn', isbn);
    setField('publisher', info.publisher);
    setField('published_year', (info.publishedDate || '').slice(0, 4));
    setField('description', stripHtml(info.description).slice(0, 1900));
    if (cover) { coverInput.value = cover; showPreview(); }
    box.classList.remove('open');
    window.toast('Details filled in - please review and save.', 'success');
  }

  function render(items) {
    if (!items.length) {
      box.innerHTML = '<div class="lookup-item muted">No results found. Try the ISBN or a different title.</div>';
      box.classList.add('open');
      return;
    }
    box.innerHTML = '';
    items.forEach((v) => {
      const i = v.volumeInfo || {};
      const thumb = i.imageLinks && i.imageLinks.smallThumbnail ? i.imageLinks.smallThumbnail.replace('http://', 'https://') : '';
      const row = document.createElement('div');
      row.className = 'lookup-item';
      row.innerHTML = (thumb ? `<img src="${esc(thumb)}" alt="" referrerpolicy="no-referrer">` : '<div class="ph"></div>') +
        `<div><div class="cell-title">${esc(i.title)}</div><div class="cell-sub">${esc((i.authors || []).join(', '))}${i.publishedDate ? ' · ' + esc(i.publishedDate.slice(0, 4)) : ''}</div></div>`;
      row.addEventListener('click', () => pick(v));
      box.appendChild(row);
    });
    box.classList.add('open');
  }

  async function search() {
    const q = input.value.trim();
    if (q.length < 2) { window.toast('Type an ISBN or a book title to search.', 'info'); return; }
    const isIsbn = /^[0-9Xx\- ]{10,17}$/.test(q);
    const query = isIsbn ? 'isbn:' + q.replace(/[- ]/g, '') : q;
    btn.classList.add('is-loading');
    try {
      const res = await fetch('https://www.googleapis.com/books/v1/volumes?maxResults=6&printType=books&q=' + encodeURIComponent(query));
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      const items = data.items || [];
      if (isIsbn && items.length === 1) pick(items[0]); else render(items);
    } catch (err) {
      window.toast('Could not reach Google Books. Check your internet connection, or fill the form manually.', 'warning');
    } finally {
      btn.classList.remove('is-loading');
    }
  }
  btn.addEventListener('click', search);
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); search(); } });
  document.addEventListener('click', (e) => { if (!e.target.closest('.lookup')) box.classList.remove('open'); });
})();
