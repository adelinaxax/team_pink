// frontend/js/object-stats-overlay.js
(() => {
  const objectEndpoint = (id) => `/api/objects/${encodeURIComponent(id)}/price-stats`;
  const areaEndpoint = (lat, lng, radius) => {
    const params = new URLSearchParams({
      lat: String(lat),
      lng: String(lng),
      radius: String(radius),
    });
    return `/api/area/price-stats?${params}`;
  };

  let overlay = null;
  let titleEl = null;
  let backBtn = null;
  let bodyEl = null;
  let loadingEl = null;
  let errorEl = null;
  let currentController = null;

  let currentMode = null; // 'object' | 'area'
  let currentPoint = null;
  let currentRadius = 1000;
  let areaReloadTimer = null;

  function fmtInt(value) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    return Math.round(Number(value)).toLocaleString('ru-RU');
  }

  function fmtNum(value, digits = 1) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    return Number(value).toLocaleString('ru-RU', {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  function fmtRadius(meters) {
    if (!Number.isFinite(Number(meters))) return '—';
    const value = Number(meters);
    if (value >= 1000) {
      return `${(value / 1000).toLocaleString('ru-RU')} км`;
    }
    return `${Math.round(value)} м`;
  }

  function fmtDistance(meters) {
    if (!Number.isFinite(meters)) return '—';
    if (meters < 1000) return `${Math.round(meters)} м`;
    return `${(meters / 1000).toFixed(1).replace('.', ',')} км`;
  }

  function fmtPriceMln(rubles) {
    if (rubles == null || !Number.isFinite(Number(rubles))) return '—';
    return `${fmtNum(Number(rubles) / 1_000_000, 2)} млн ₽`;
  }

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

    backBtn = document.createElement('button');
    backBtn.type = 'button';
    backBtn.className = 'object-stats-back';
    backBtn.textContent = '← Радиус';
    backBtn.title = 'Вернуться к сводке по радиусу';
    backBtn.hidden = true;
    backBtn.addEventListener('click', () => {
      if (currentPoint) loadArea(currentPoint.lat, currentPoint.lng, currentRadius);
    });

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

    header.append(backBtn, titleEl, closeBtn);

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

  function clearDynamicContent() {
    bodyEl.querySelectorAll('.object-stats-content').forEach((el) => el.remove());
  }

  function hide() {
    if (!overlay) return;
    overlay.hidden = true;
    overlay.classList.remove('is-area-mode');
    currentMode = null;
    window.clearTimeout(areaReloadTimer);
    currentController?.abort();
    currentController = null;
    updateAreaButton();
  }

  function showLoading(title, mode) {
    ensureOverlay();
    currentMode = mode;
    overlay.hidden = false;
    overlay.classList.toggle('is-area-mode', mode === 'area');
    backBtn.hidden = !(mode === 'object' && currentPoint);
    titleEl.textContent = title || 'Статистика';
    loadingEl.hidden = false;
    loadingEl.textContent =
      mode === 'area' ? 'Считаем сводку по локации…' : 'Загружаем статистику…';
    errorEl.hidden = true;
    clearDynamicContent();
    updateAreaButton();
  }

  function showError(message) {
    loadingEl.hidden = true;
    errorEl.hidden = false;
    errorEl.textContent = message;
  }

  function makeKpiCard(label, value, sub = '', accent = false) {
    const card = document.createElement('div');
    card.className = accent ? 'area-kpi-card is-accent' : 'area-kpi-card';

    const labelEl = document.createElement('span');
    labelEl.className = 'area-kpi-label';
    labelEl.textContent = label;

    const valEl = document.createElement('strong');
    valEl.className = 'area-kpi-value';
    valEl.textContent = value;

    card.append(labelEl, valEl);

    if (sub) {
      const subEl = document.createElement('span');
      subEl.className = 'area-kpi-sub';
      subEl.textContent = sub;
      card.append(subEl);
    }
    return card;
  }

  function renderObjectCharts(data) {
    if (data.object?.name) titleEl.textContent = data.object.name;
    loadingEl.hidden = true;
    errorEl.hidden = true;

    const wrap = document.createElement('div');
    wrap.className = 'object-stats-content';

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

    wrap.append(price, rooms);
    bodyEl.append(wrap);
  }

  function renderObjectsTable(rows) {
    const section = document.createElement('section');
    section.className = 'object-stats-chart';

    const heading = document.createElement('h3');
    heading.textContent = `Сравнение ЖК в радиусе (${rows.length})`;
    section.append(heading);

    if (!rows.length) {
      const empty = document.createElement('p');
      empty.className = 'muted';
      empty.textContent = 'Объекты не найдены';
      section.append(empty);
      return section;
    }

    const sortState = { key: 'distance_m', dir: 1 };

    const tableWrap = document.createElement('div');
    tableWrap.className = 'area-table-wrap';

    const table = document.createElement('table');
    table.className = 'area-objects-table';

    const thead = document.createElement('thead');
    const headRow = document.createElement('tr');
    const columns = [
      { key: 'name', label: 'Объект', numeric: false },
      { key: 'distance_m', label: 'Дист.', numeric: true },
      { key: 'price_m2', label: '₽/м²', numeric: true },
      { key: 'sales_pace', label: 'ДДУ/м', numeric: true },
      { key: 'sell_through_pct', label: 'Прод.', numeric: true },
    ];

    const tbody = document.createElement('tbody');

    function drawRows() {
      const sorted = [...rows].sort((a, b) => {
        const av = a[sortState.key];
        const bv = b[sortState.key];
        if (av == null && bv == null) return 0;
        if (av == null) return 1;
        if (bv == null) return -1;
        if (typeof av === 'string') return av.localeCompare(bv, 'ru') * sortState.dir;
        return (av - bv) * sortState.dir;
      });

      tbody.replaceChildren();
      sorted.forEach((obj) => {
        const tr = document.createElement('tr');
        tr.className = 'area-object-row';
        tr.title = 'Открыть детальную статистику объекта';

        const tdName = document.createElement('td');
        tdName.className = 'col-name';
        const nameSpan = document.createElement('strong');
        nameSpan.textContent = obj.name;
        const metaSpan = document.createElement('span');
        metaSpan.className = 'row-sub';
        const metaParts = [];
        if (obj.site_status) metaParts.push(obj.site_status);
        if (obj.ready_date) metaParts.push(obj.ready_date.slice(0, 4));
        if (obj.total_lots) metaParts.push(`${obj.total_lots} кв.`);
        metaSpan.textContent = metaParts.join(' · ');
        tdName.append(nameSpan, metaSpan);

        const tdDist = document.createElement('td');
        tdDist.className = 'col-num';
        tdDist.textContent = fmtDistance(obj.distance_m);

        const tdPrice = document.createElement('td');
        tdPrice.className = 'col-num';
        tdPrice.textContent = obj.price_m2
          ? `${Math.round(obj.price_m2 / 1000)}к`
          : (obj.accumulated_m2 ? `${Math.round(obj.accumulated_m2 / 1000)}к*` : '—');
        if (!obj.price_m2 && obj.accumulated_m2) {
          tdPrice.title = `Накопленная средняя: ${fmtInt(obj.accumulated_m2)} ₽/м²`;
        } else if (obj.price_m2) {
          tdPrice.title = `По новым ДДУ: ${fmtInt(obj.price_m2)} ₽/м²`;
        }

        const tdPace = document.createElement('td');
        tdPace.className = 'col-num';
        tdPace.textContent = obj.sales_pace != null ? fmtNum(obj.sales_pace, 1) : '—';

        const tdSell = document.createElement('td');
        tdSell.className = 'col-num';
        tdSell.textContent = obj.sell_through_pct != null ? `${Math.round(obj.sell_through_pct)}%` : '—';

        tr.append(tdName, tdDist, tdPrice, tdPace, tdSell);
        tr.addEventListener('click', () => {
          window.kazanMap?.openObject(obj.id);
          loadObject(obj.id, obj.name);
        });
        tbody.append(tr);
      });
    }

    function updateSortHeaders() {
      headRow.querySelectorAll('th').forEach((el) => {
        const isCurrent = el.dataset.key === sortState.key;
        el.classList.toggle('is-sorted', isCurrent);
        el.textContent = isCurrent
          ? `${el.dataset.label} ${sortState.dir === 1 ? '↑' : '↓'}`
          : el.dataset.label;
      });
    }

    columns.forEach((col) => {
      const th = document.createElement('th');
      th.className = col.numeric ? 'col-num is-sortable' : 'is-sortable';
      th.dataset.key = col.key;
      th.dataset.label = col.label;
      th.addEventListener('click', () => {
        if (sortState.key === col.key) {
          sortState.dir *= -1;
        } else {
          sortState.key = col.key;
          sortState.dir = col.key === 'distance_m' || col.key === 'name' ? 1 : -1;
        }
        updateSortHeaders();
        drawRows();
      });
      headRow.append(th);
    });
    updateSortHeaders();

    thead.append(headRow);
    table.append(thead, tbody);
    tableWrap.append(table);
    section.append(tableWrap);

    const hint = document.createElement('p');
    hint.className = 'area-table-hint';
    hint.textContent = '* указана накопленная средняя (нет свежих дельт). Клик по строке открывает графики ЖК.';
    section.append(hint);

    drawRows();
    return section;
  }

  function renderAreaStats(data) {
    loadingEl.hidden = true;
    errorEl.hidden = true;

    const rLabel = fmtRadius(data.area?.radius ?? currentRadius);
    titleEl.textContent = `Аналитика в радиусе ${rLabel}`;

    const wrap = document.createElement('div');
    wrap.className = 'object-stats-content';

    const kpis = data.kpis || {};
    if (!kpis.objects_total) {
      const empty = document.createElement('p');
      empty.className = 'muted';
      empty.textContent = 'В выбранном радиусе нет объектов. Попробуйте увеличить радиус или сместить точку.';
      wrap.append(empty);
      bodyEl.append(wrap);
      return;
    }

    // 1. Сетка KPI
    const kpiGrid = document.createElement('div');
    kpiGrid.className = 'area-kpi-grid';

    const priceSubParts = [];
    if (kpis.median_object_m2) priceSubParts.push(`медиана ${fmtInt(kpis.median_object_m2)} ₽`);
    if (kpis.yoy_change_pct != null) {
      const sign = kpis.yoy_change_pct > 0 ? '+' : '';
      priceSubParts.push(`${sign}${fmtNum(kpis.yoy_change_pct, 1)}% г/г`);
    }
    kpiGrid.append(
      makeKpiCard(
        'Цена м² (новые ДДУ)',
        kpis.avg_new_m2 ? `${fmtInt(kpis.avg_new_m2)} ₽` : '—',
        priceSubParts.join(' · '),
        true
      )
    );

    let rangeVal = '—';
    if (kpis.min_object_m2 && kpis.max_object_m2) {
      const minK = Math.round(kpis.min_object_m2 / 1000);
      const maxK = Math.round(kpis.max_object_m2 / 1000);
      rangeVal = minK === maxK ? `${minK}к ₽` : `${minK}–${maxK}к ₽`;
    }
    kpiGrid.append(
      makeKpiCard(
        'Разброс по ЖК / накопл.',
        rangeVal,
        kpis.accumulated_m2 ? `накопл. ср. ${fmtInt(kpis.accumulated_m2)} ₽/м²` : ''
      )
    );

    const demandSubParts = [];
    if (kpis.monthly_area) demandSubParts.push(`${fmtInt(kpis.monthly_area)} м²/мес.`);
    if (kpis.monthly_revenue_mln) demandSubParts.push(`~${fmtNum(kpis.monthly_revenue_mln, 1)} млн ₽/мес.`);
    kpiGrid.append(
      makeKpiCard(
        'Спрос в локации',
        kpis.monthly_ddu != null ? `${fmtNum(kpis.monthly_ddu, 1)} ДДУ/мес.` : '—',
        demandSubParts.join(' · ')
      )
    );

    kpiGrid.append(
      makeKpiCard(
        'Средний чек сделки',
        kpis.avg_deal_price ? fmtPriceMln(kpis.avg_deal_price) : '—',
        kpis.avg_deal_area ? `ср. лот ${fmtNum(kpis.avg_deal_area, 1)} м²` : ''
      )
    );

    kpiGrid.append(
      makeKpiCard(
        'Объектов в радиусе',
        String(kpis.objects_total),
        `строятся: ${kpis.objects_building ?? 0} · сданы: ${kpis.objects_ready ?? 0} · с ДДУ: ${kpis.objects_with_sales ?? 0}`
      )
    );

    const stockSubParts = [];
    if (kpis.total_lots) stockSubParts.push(`всего ${fmtInt(kpis.total_lots)} кв.`);
    if (kpis.avg_lot_area) stockSubParts.push(`ср. ${fmtNum(kpis.avg_lot_area, 1)} м²`);
    kpiGrid.append(
      makeKpiCard(
        'Распроданность',
        kpis.sell_through_pct != null ? `${fmtNum(kpis.sell_through_pct, 1)}%` : '—',
        stockSubParts.join(' · ')
      )
    );

    if (kpis.commercial_avg_m2 || kpis.parking_avg_unit_price) {
      if (kpis.commercial_avg_m2) {
        kpiGrid.append(
          makeKpiCard(
            'Нежилые (коммерция)',
            `${fmtInt(kpis.commercial_avg_m2)} ₽/м²`,
            kpis.commercial_sold_count ? `продано ${fmtInt(kpis.commercial_sold_count)} ДДУ` : ''
          )
        );
      }
      if (kpis.parking_avg_unit_price) {
        kpiGrid.append(
          makeKpiCard(
            'Машино-места',
            fmtPriceMln(kpis.parking_avg_unit_price),
            kpis.parking_sold_count ? `продано ${fmtInt(kpis.parking_sold_count)} шт.` : ''
          )
        );
      }
    }

    wrap.append(kpiGrid);

    // 2. Чипы сроков ввода
    if (Array.isArray(data.delivery_breakdown) && data.delivery_breakdown.length) {
      const chipsWrap = document.createElement('div');
      chipsWrap.className = 'area-delivery-chips';
      const cap = document.createElement('span');
      cap.className = 'area-chips-label';
      cap.textContent = 'Сроки ввода:';
      chipsWrap.append(cap);

      data.delivery_breakdown.forEach((item) => {
        const chip = document.createElement('span');
        chip.className = 'area-chip';
        chip.textContent = `${item.label}: ${item.count}`;
        chipsWrap.append(chip);
      });
      wrap.append(chipsWrap);
    }

    // 3. Графики
    const charts = [
      ['Динамика цены м² в локации', data.price_svg],
      ['Объём продаж (ДДУ по месяцам)', data.demand_svg],
      ['Оценка цены м² по комнатности', data.rooms_svg],
      ['Квартирография (структура предложения)', data.inventory_svg],
    ];
    charts.forEach(([title, svgHtml]) => {
      const sec = document.createElement('section');
      sec.className = 'object-stats-chart';
      sec.innerHTML = `<h3>${title}</h3>` + (svgHtml || '<p class="muted">Нет данных</p>');
      wrap.append(sec);
    });

    // 4. Таблица ЖК
    wrap.append(renderObjectsTable(data.objects_table || []));

    bodyEl.append(wrap);
  }

  async function loadObject(id, name) {
    window.clearTimeout(areaReloadTimer);
    currentController?.abort();
    showLoading(name, 'object');
    const controller = new AbortController();
    currentController = controller;
    try {
      const response = await fetch(objectEndpoint(id), {
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      });
      if (!response.ok) {
        if (response.status === 404) {
          throw new Error('Для этого объекта пока нет статистики.');
        }
        throw new Error(`Сервер вернул ошибку ${response.status}`);
      }
      const data = await response.json();
      if (currentController !== controller) return;
      renderObjectCharts(data);
    } catch (error) {
      if (error.name === 'AbortError') return;
      if (currentController !== controller) return;
      showError(error.message);
    }
  }

  async function loadArea(lat, lng, radius) {
    window.clearTimeout(areaReloadTimer);
    currentController?.abort();
    showLoading(`Аналитика в радиусе ${fmtRadius(radius)}`, 'area');
    const controller = new AbortController();
    currentController = controller;
    try {
      const response = await fetch(areaEndpoint(lat, lng, radius), {
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      });
      if (!response.ok) {
        throw new Error(`Сервер вернул ошибку ${response.status}`);
      }
      const data = await response.json();
      if (currentController !== controller) return;
      renderAreaStats(data);
    } catch (error) {
      if (error.name === 'AbortError') return;
      if (currentController !== controller) return;
      showError(error.message);
    }
  }

  function updateAreaButton() {
    const btn = document.getElementById('area-stats-btn');
    if (!btn) return;
    btn.hidden = !currentPoint;
    btn.title = `Сводная аналитика в радиусе ${fmtRadius(currentRadius)}`;
    btn.setAttribute(
      'aria-expanded',
      String(Boolean(currentMode === 'area' && overlay && !overlay.hidden))
    );
  }

  // События карты и панели
  window.addEventListener('analysispointchange', (event) => {
    currentPoint = event.detail;
    updateAreaButton();
    if (currentMode === 'area' && overlay && !overlay.hidden) {
      loadArea(currentPoint.lat, currentPoint.lng, currentRadius);
    } else if (backBtn && currentMode === 'object') {
      backBtn.hidden = false;
    }
  });

  window.addEventListener('analysisradiuschange', (event) => {
    currentRadius = event.detail.radius;
    updateAreaButton();
    if (currentMode === 'area' && currentPoint && overlay && !overlay.hidden) {
      window.clearTimeout(areaReloadTimer);
      areaReloadTimer = window.setTimeout(() => {
        if (currentMode === 'area' && currentPoint && overlay && !overlay.hidden) {
          loadArea(currentPoint.lat, currentPoint.lng, currentRadius);
        }
      }, 260);
    }
  });

  window.addEventListener('analysispointreset', () => {
    currentPoint = null;
    updateAreaButton();
    hide();
  });

  // Клик по маркеру на карте
  window.addEventListener('objectmarkerselect', (event) => {
    const id = event.detail?.id;
    if (id == null) return;
    const card = document.querySelector(
      `.object-card[data-object-id="${CSS.escape(String(id))}"]`
    );
    const name = card?.querySelector('h3')?.textContent?.trim();
    loadObject(id, name);
  });

  function init() {
    const slider = document.getElementById('radius-slider');
    const initialRadius = Number(slider?.getAttribute('aria-valuenow'));
    if (Number.isFinite(initialRadius) && initialRadius >= 100) {
      currentRadius = initialRadius;
    }

    const areaBtn = document.getElementById('area-stats-btn');
    if (areaBtn) {
      areaBtn.addEventListener('click', () => {
        if (!currentPoint) return;
        if (currentMode === 'area' && overlay && !overlay.hidden) {
          hide();
          return;
        }
        loadArea(currentPoint.lat, currentPoint.lng, currentRadius);
      });
    }
    updateAreaButton();

    const list = document.getElementById('object-list');
    if (!list) return;
    list.addEventListener('click', (e) => {
      const card = e.target.closest('.object-card');
      if (!card) return;
      const id = card.dataset.objectId;
      const name = card.querySelector('h3')?.textContent?.trim();
      loadObject(id, name);
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.ObjectStatsOverlay = Object.freeze({
    show: loadObject,
    showArea: loadArea,
    hide,
  });
})();