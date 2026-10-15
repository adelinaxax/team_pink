(() => {
  const slider = document.getElementById('radius-slider');
  const radiusValue = document.getElementById('radius-value');
  const presets = [...document.querySelectorAll('.preset-button')];
  const list = document.getElementById('object-list');
  const count = document.getElementById('results-count');
  const state = document.getElementById('results-state');

  let point = null;
  let radius = Number(slider.value);
  let requestId = 0;

  function emitRadius() {
    radius = Number(slider.value);
    radiusValue.value = `${radius >= 1000 ? '1 км' : `${radius} м`}`;
    radiusValue.textContent = radiusValue.value;
    presets.forEach((button) => {
      button.classList.toggle('is-active', Number(button.dataset.radius) === radius);
    });
    window.dispatchEvent(new CustomEvent('analysisradiuschange', { detail: { radius } }));
  }

  function render() {
    if (!point) {
      count.textContent = '—';
      list.replaceChildren();
      state.hidden = true;
      state.className = 'results-state';
      window.kazanMap?.showObjects([]);
      return;
    }

    const currentRequest = ++requestId;
    count.textContent = '…';
    state.hidden = false;
    state.className = 'results-state';
    state.textContent = 'Загружаем объекты…';
    list.replaceChildren();

    window.ObjectsApi.getObjects({ ...point, radius })
      .then((nearby) => {
        if (currentRequest !== requestId) return;
        count.textContent = String(nearby.length);
        state.hidden = nearby.length > 0;
        state.className = 'results-state';
        state.textContent = 'В радиусе ничего не найдено. Попробуйте увеличить радиус.';
        list.replaceChildren(...nearby.map(createObjectCard));
        window.kazanMap?.showObjects(nearby);
      })
      .catch((error) => {
        if (currentRequest !== requestId) return;
        state.hidden = false;
        state.className = 'results-state is-error';
        state.textContent = `Не удалось загрузить объекты: ${error.message}`;
        count.textContent = '—';
        window.kazanMap?.showObjects([]);
      });
  }

  function createObjectCard(object) {
    const item = document.createElement('li');
    item.className = 'object-card';
    item.dataset.objectId = object.id;
    item.tabIndex = 0;

    const name = document.createElement('h4');
    name.textContent = object.name;
    const address = document.createElement('p');
    address.textContent = object.address;
    const meta = document.createElement('div');
    meta.className = 'object-meta';
    const distance = document.createElement('span');
    distance.textContent = formatDistance(object.distance_m);
    const price = document.createElement('strong');
    price.textContent = 'Цена: —';
    const salesPace = document.createElement('strong');
    salesPace.textContent = 'Темп: —';
    meta.append(distance, price, salesPace);
    item.append(name, address, meta);

    item.addEventListener('mouseenter', () => highlight(object.id));
    item.addEventListener('mouseleave', () => highlight(null));
    item.addEventListener('focus', () => highlight(object.id));
    item.addEventListener('blur', () => highlight(null));
    item.addEventListener('click', () => window.kazanMap?.openObject(object.id));
    item.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        window.kazanMap?.openObject(object.id);
      }
    });
    return item;
  }

  function formatDistance(meters) {
    return meters < 1000 ? `${Math.round(meters)} м` : `${(meters / 1000).toFixed(1)} км`;
  }

  function highlight(id) {
    list.querySelectorAll('.object-card').forEach((item) => {
      item.classList.toggle('is-highlighted', item.dataset.objectId === id);
    });
    window.kazanMap?.highlightObject(id);
  }

  window.addEventListener('analysispointchange', (event) => {
    point = event.detail;
    render();
  });
  window.addEventListener('analysisradiuschange', (event) => {
    radius = event.detail.radius;
    render();
  });
  window.addEventListener('objectmarkerfocus', (event) => {
    highlight(event.detail.id);
  });

  slider.addEventListener('input', emitRadius);
  presets.forEach((button) => button.addEventListener('click', () => {
    slider.value = button.dataset.radius;
    emitRadius();
  }));

  emitRadius();
})();
