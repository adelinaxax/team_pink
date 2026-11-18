// frontend/object-stats-overlay.js
(() => {
  const endpoint = (id) => `/api/objects/${encodeURIComponent(id)}/price-stats`;

  let overlay = null;
  let titleEl = null;
  let bodyEl = null;
  let loadingEl = null;
  let errorEl = null;
  let currentController = null;

  function ensureOverlay() {
    if (overlay) return;

    overlay = document.createElement('div');
    overlay.className = 'object-stats-overlay';
    overlay.hidden = true;
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-labelledby', 'object-stats-title');

    const panel = document.createElement('div');
    panel.className = 'object-stats-panel';

    const header = document.createElement('div');
    header.className = 'object-stats-header';

    titleEl = document.createElement('h2');
    titleEl.id = 'object-stats-title';
    titleEl.className = 'object-stats-title';
    titleEl.textContent = 'Статистика';

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'object-stats-close';
    closeBtn.setAttribute('aria-label', 'Закрыть статистику');
    closeBtn.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="2" stroke-linecap="round" aria-hidden="true">' +
      '<path d="M6 6l12 12M18 6L6 18"/></svg>';
    closeBtn.addEventListener('click', hide);

    header.append(titleEl, closeBtn);

    bodyEl = document.createElement('div');
    bodyEl.className = 'object-stats-body';

    loadingEl = document.createElement('p');
    loadingEl.className = 'object-stats-loading';
    loadingEl.textContent = 'Загружаем статистику…';

    errorEl = document.createElement('p');
    errorEl.className = 'object-stats-error';
    errorEl.hidden = true;

    bodyEl.append(loadingEl, errorEl);
    panel.append(header, bodyEl);
    overlay.append(panel);

    const host = document.querySelector('.map-section') || document.body;
    host.appendChild(overlay);

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !overlay.hidden) hide();
    });
  }

  function hide() {
    if (!overlay) return;
    overlay.hidden = true;
    currentController?.abort();
    currentController = null;
  }

  function showLoading(name) {
    ensureOverlay();
    overlay.hidden = false;
    titleEl.textContent = name || 'Статистика';
    loadingEl.hidden = false;
    errorEl.hidden = true;
    bodyEl.querySelectorAll('.object-stats-chart').forEach((el) => el.remove());
  }

  function showError(message) {
    loadingEl.hidden = true;
    errorEl.hidden = false;
    errorEl.textContent = message;
  }

  function renderCharts(data) {
    if (data.object?.name) titleEl.textContent = data.object.name;
    loadingEl.hidden = true;
    errorEl.hidden = true;

    const price = document.createElement('section');
    price.className = 'object-stats-chart';
    price.innerHTML =
      '<h3>Цена м² по месяцам</h3>' +
      (data.price_svg || '<p class="muted">Нет данных</p>');

    const rooms = document.createElement('section');
    rooms.className = 'object-stats-chart';
    rooms.innerHTML =
      '<h3>Цена м² по типу квартиры</h3>' +
      (data.rooms_svg || '<p class="muted">Нет данных для расчёта</p>');

    bodyEl.append(price, rooms);
  }

  async function load(id, name) {
    showLoading(name);
    const controller = new AbortController();
    currentController = controller;
    try {
      const response = await fetch(endpoint(id), {
        headers: { Accept: 'application/json' },
        signal: controller.signal
      });
      if (!response.ok) {
        if (response.status === 404) {
          throw new Error('Для этого объекта пока нет статистики.');
        }
        throw new Error(`Сервер вернул ошибку ${response.status}`);
      }
      const data = await response.json();
      if (currentController !== controller) return;
      renderCharts(data);
    } catch (error) {
      if (error.name === 'AbortError') return;
      if (currentController !== controller) return;
      showError(error.message);
    }
  }

  // Клик по маркеру на карте
  window.addEventListener('objectmarkerselect', (event) => {
    const id = event.detail?.id;
    if (id == null) return; // клик по пустой карте — не закрываем
    const card = document.querySelector(
      `.object-card[data-object-id="${CSS.escape(String(id))}"]`
    );
    const name = card?.querySelector('h3')?.textContent?.trim();
    load(id, name);
  });

  // Клик по карточке в левом списке (panel.js не шлёт objectmarkerselect)
  function init() {
    const list = document.getElementById('object-list');
    if (!list) return;
    list.addEventListener('click', (e) => {
      const card = e.target.closest('.object-card');
      if (!card) return;
      const id = card.dataset.objectId;
      const name = card.querySelector('h3')?.textContent?.trim();
      load(id, name);
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.ObjectStatsOverlay = Object.freeze({ show: load, hide });
})();