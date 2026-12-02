(() => {
  const slider = document.getElementById('radius-slider');
  const radiusValue = document.getElementById('radius-value');
  const presets = [...document.querySelectorAll('.preset-button')];
  const list = document.getElementById('object-list');
  const state = document.getElementById('results-state');
  const summary = document.getElementById('results-summary');
  const count = document.getElementById('results-count');
  const resetButton = document.getElementById('reset-point');
  const priceFilter = document.getElementById('price-filter');

  const RADIUS_STOPS = [
    ...Array.from({ length: 10 }, (_, index) => 100 + index * 100),
    250,
    ...Array.from({ length: 16 }, (_, index) => 1250 + index * 250),
  ].sort((left, right) => left - right);

  function nearestRadius(meters) {
    const value = Number(meters);
    if (!Number.isFinite(value)) return 1000;
    return RADIUS_STOPS.reduce((best, stop) => (
      Math.abs(stop - value) < Math.abs(best - value) ? stop : best
    ));
  }

  slider.min = '0';
  slider.max = String(RADIUS_STOPS.length - 1);
  slider.step = '1';
  slider.value = String(RADIUS_STOPS.indexOf(1000));

  let point = null;
  let loadedObjects = [];
  let radius = Number(slider.value);
  let requestId = 0;
  let renderTimer;
  let selectedObjectId = null;
  let highlightedObjectId = null;

  function formatRadius(value) {
    return value >= 1000 ? `${(value / 1000).toLocaleString('ru-RU')} км` : `${value} м`;
  }

  function updateRadiusSliderProgress() {
    const index = Number(slider.value);
    const maxIndex = Number(slider.max);
    const progress = maxIndex > 0 ? (index / maxIndex) * 100 : 0;
    slider.style.setProperty('--range-progress', `${progress}%`);
  }

  function pluralizeObjects(value) {
    const lastTwo = value % 100;
    if (lastTwo >= 11 && lastTwo <= 14) return 'объектов';
    const last = value % 10;
    if (last === 1) return 'объект';
    if (last >= 2 && last <= 4) return 'объекта';
    return 'объектов';
  }

  function hasPricePerSquareMeter(object) {
    return Boolean(object.price);
  }

  function emitRadius() {
    radius = RADIUS_STOPS[Number(slider.value)] ?? 1000;
    updateRadiusSliderProgress();
    const label = formatRadius(radius);
    radiusValue.value = label;
    radiusValue.textContent = label;
    slider.setAttribute('aria-valuenow', String(radius));
    slider.setAttribute('aria-valuetext', label);
    presets.forEach((button) => {
      button.classList.toggle('is-active', Number(button.dataset.radius) === radius);
    });
    window.dispatchEvent(new CustomEvent('analysisradiuschange', { detail: { radius } }));
  }

  function showSkeletons() {
    window.FormulaPopover?.close(true);
    list.replaceChildren(...Array.from({ length: 3 }, () => {
      const card = document.createElement('li');
      card.className = 'skeleton-card';
      card.setAttribute('aria-hidden', 'true');
      card.innerHTML = '<span></span><span></span><span></span>';
      return card;
    }));
  }

  function renderObjects(objects) {
    window.FormulaPopover?.close(true);
    const filteredObjects = priceFilter.checked
      ? objects.filter(hasPricePerSquareMeter)
      : objects;
    const numberedObjects = filteredObjects.map((object, index) => ({
      ...object,
      number: index + 1
    }));
    const visibleObjectIds = new Set(numberedObjects.map((object) => String(object.id)));

    if (selectedObjectId && !visibleObjectIds.has(selectedObjectId)) {
      selectObject(null);
      window.ObjectStatsOverlay?.hide();
    }
    if (highlightedObjectId && !visibleObjectIds.has(highlightedObjectId)) {
      highlight(null);
    }

    count.textContent = priceFilter.checked
      ? `С ценой за м²: ${numberedObjects.length} из ${objects.length}`
      : `Найдено ${objects.length} ${pluralizeObjects(objects.length)} в радиусе ${formatRadius(radius)}`;
    state.hidden = numberedObjects.length > 0;
    state.className = 'results-state';
    state.textContent = objects.length > 0 && priceFilter.checked
      ? 'В радиусе нет объектов с доступной ценой за м².'
      : 'Объекты не найдены.';
    list.replaceChildren(...numberedObjects.map(createObjectCard));
    window.kazanMap?.showObjects(numberedObjects);
  }

  function render() {
    window.clearTimeout(renderTimer);
    if (!point) {
      requestId += 1;
      window.FormulaPopover?.close(true);
      summary.hidden = true;
      count.textContent = '';
      loadedObjects = [];
      state.hidden = false;
      state.className = 'results-state';
      state.textContent = 'Кликните на карту, чтобы выбрать точку';
      list.replaceChildren();
      window.kazanMap?.showObjects([]);
      return;
    }

    const currentRequest = ++requestId;
    summary.hidden = true;
    count.textContent = '';
    state.hidden = true;
    showSkeletons();

    window.ObjectsApi.getObjects({ ...point, radius })
      .then((objects) => {
        if (currentRequest !== requestId) return;
        loadedObjects = objects;
        summary.hidden = false;
        renderObjects(loadedObjects);
      })
      .catch((error) => {
        if (currentRequest !== requestId) return;
        summary.hidden = true;
        loadedObjects = [];
        state.hidden = false;
        state.className = 'results-state is-error';
        state.textContent = `Не удалось загрузить объекты: ${error.message}`;
        list.replaceChildren();
        window.kazanMap?.showObjects([]);
      });
  }

  function createObjectCard(object) {
    const item = document.createElement('li');
    item.className = 'object-card';
    item.dataset.objectId = String(object.id);
    item.tabIndex = 0;
    const nameText = object.name || `Объект №${object.id}`;
    item.setAttribute('aria-label', `${object.number}. ${nameText}, ID ${object.id}, ${formatDistance(object.distance_m)}`);

    const cardHeading = document.createElement('div');
    cardHeading.className = 'object-card-heading';
    const number = document.createElement('span');
    number.className = 'object-number';
    number.textContent = String(object.number);
    const name = document.createElement('h3');
    name.textContent = `${nameText} (ID: ${object.id})`;
    cardHeading.append(number, name);

    const address = document.createElement('p');
    address.className = 'object-address';
    address.textContent = object.address || 'Адрес не указан';

    const distance = document.createElement('p');
    distance.className = 'object-distance';
    distance.textContent = formatDistance(object.distance_m);

    const metrics = [];
    if (object.site_status) metrics.push(createMetric('Статус', object.site_status));
    if (object.ready_date) metrics.push(createMetric('Дата ввода / план', object.ready_date));

    if (hasPricePerSquareMeter(object)) {
      metrics.push(
        createMetric('Цена за м²', `~${object.price.toLocaleString('ru-RU')} ₽`, {
          key: `card_price_${object.id}`,
          scope: 'sidebar',
          formulaSpec: () => ({
            title: 'Цена за м² (новые ДДУ)',
            desc: 'Прирост стоимости проданных квартир между двумя последними декларациями, делённый на прирост их площади.',
            formula: `ΔЦена ДДУ ÷ ΔПлощадь ≈ ${object.price.toLocaleString('ru-RU')} ₽/м²`,
            meta: 'Точные суммы и помесячный график — по клику на карточку ЖК',
          }),
        })
      );
    }
    if (object.sales_pace) {
      metrics.push(
        createMetric('Темп продаж', `${object.sales_pace} ДДУ/мес.`, {
          key: `card_pace_${object.id}`,
          scope: 'sidebar',
          formulaSpec: () => ({
            title: 'Темп продаж ЖК',
            desc: 'Прирост заключённых договоров ДДУ между двумя последними отчётами ПД, делённый на число месяцев между ними.',
            formula: `ΔДДУ ÷ Δмес. = ${object.sales_pace} ДДУ/мес.`,
            meta: 'Точное число договоров и период — по клику на карточку ЖК',
          }),
        })
      );
    }

    const details = document.createElement('div');
    details.className = 'object-details';
    details.append(...metrics);

    item.append(
      window.ObjectMedia.create(object.image_url, nameText, 'object-card-media'),
      cardHeading,
      address,
      distance
    );
    if (metrics.length) item.append(details);
    item.addEventListener('mouseenter', () => highlight(object.id));
    item.addEventListener('mouseleave', () => highlight(null));
    item.addEventListener('focus', () => highlight(object.id));
    item.addEventListener('blur', () => highlight(null));
    item.addEventListener('click', (event) => {
      if (event.target.closest('[data-formula-trigger]')) return;
      selectObject(object.id);
      window.kazanMap?.openObject(object.id);
    });
    item.addEventListener('keydown', (event) => {
      if (event.target.closest('[data-formula-trigger]')) return;
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        selectObject(object.id);
        window.kazanMap?.openObject(object.id);
      }
    });
    return item;
  }

  function createMetric(label, value, formulaOptions = null) {
    const metric = document.createElement('div');
    metric.className = 'object-metric';

    const head = document.createElement('div');
    head.className = 'object-metric-head';
    const metricLabel = document.createElement('span');
    metricLabel.className = 'object-metric-label';
    metricLabel.textContent = label;
    head.append(metricLabel);

    const metricValue = document.createElement('strong');
    metricValue.textContent = value;
    metric.append(head, metricValue);

    if (formulaOptions?.formulaSpec && window.FormulaPopover) {
      window.FormulaPopover.attach(metric, formulaOptions.formulaSpec, {
        key: formulaOptions.key,
        scope: formulaOptions.scope,
      });
    }
    return metric;
  }

  function formatDistance(meters) {
    if (meters < 1000) return `${Math.round(meters)} м`;
    return `${(meters / 1000).toFixed(1).replace('.', ',')} км`;
  }

  function highlight(id) {
    highlightedObjectId = id == null ? null : String(id);
    updateHighlights();
  }

  function selectObject(id, shouldScroll = false) {
    selectedObjectId = id == null ? null : String(id);
    updateHighlights();
    if (shouldScroll && selectedObjectId) {
      [...list.querySelectorAll('.object-card')]
        .find((item) => item.dataset.objectId === selectedObjectId)
        ?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }

  function updateHighlights() {
    list.querySelectorAll('.object-card').forEach((item) => {
      item.classList.toggle('is-highlighted', item.dataset.objectId === highlightedObjectId);
      item.classList.toggle('is-selected', item.dataset.objectId === selectedObjectId);
    });
    window.kazanMap?.highlightObject(highlightedObjectId);
  }

  window.addEventListener('analysispointchange', (event) => {
    point = event.detail;
    selectObject(null);
    render();
  });
  window.addEventListener('analysisradiuschange', (event) => {
    radius = event.detail.radius;
    window.clearTimeout(renderTimer);
    renderTimer = window.setTimeout(render, 200);
  });
  window.addEventListener('analysispointreset', () => {
    point = null;
    selectObject(null);
    render();
  });
  window.addEventListener('objectmarkerfocus', (event) => highlight(event.detail.id));
  window.addEventListener('objectmarkerselect', (event) => {
    selectObject(event.detail.id, event.detail.id != null);
  });

  slider.addEventListener('input', emitRadius);
  presets.forEach((button) => button.addEventListener('click', () => {
    slider.value = String(RADIUS_STOPS.indexOf(Number(button.dataset.radius)));
    emitRadius();
  }));
  resetButton.addEventListener('click', () => window.kazanMap?.resetPoint());
  priceFilter.addEventListener('change', () => {
    if (point) renderObjects(loadedObjects);
  });

  window.kazanPanel = {
    setRadius(meters) {
      const snapped = nearestRadius(meters);
      if (snapped < 100 || snapped > 5000) return;
      slider.value = String(RADIUS_STOPS.indexOf(snapped));
      emitRadius();
    },
  };

  emitRadius();
})();