(() => {
  const coordinates = document.getElementById('point-coordinates');
  const mapMessage = document.getElementById('map-message');
  const mapLoading = document.getElementById('map-loading');
  let messageTimer;

  function showMessage(text) {
    mapMessage.textContent = text;
    mapMessage.hidden = false;
    window.clearTimeout(messageTimer);
    messageTimer = window.setTimeout(() => { mapMessage.hidden = true; }, 3200);
  }

  function updateUrl(values) {
    const url = new URL(window.location.href);
    Object.entries(values).forEach(([key, value]) => {
      if (value === null || value === undefined) url.searchParams.delete(key);
      else url.searchParams.set(key, String(value));
    });
    window.history.replaceState({}, '', url);
  }

  window.addEventListener('analysispointchange', (event) => {
    const { lat, lng } = event.detail;
    coordinates.textContent = `${lat.toFixed(5)}, ${lng.toFixed(5)}`;
    mapMessage.hidden = true;
    updateUrl({ lat, lng });
  });

  window.addEventListener('analysisradiuschange', (event) => {
    updateUrl({ radius: event.detail.radius });
  });

  window.addEventListener('mapready', () => {
    mapLoading.hidden = true;
  }, { once: true });

  window.addEventListener('maploaderror', () => {
    mapLoading.hidden = true;
    showMessage('Не удалось загрузить стиль карты. Проверьте подключение к интернету.');
  });

  window.addEventListener('analysispointinvalid', () => {
    showMessage('Точка должна находиться в пределах Казани.');
  });

  window.addEventListener('analysispointreset', () => {
    coordinates.textContent = 'Не выбрана';
    mapMessage.hidden = true;
    document.getElementById('search-status').hidden = true;
    updateUrl({ lat: null, lng: null });
  });

  window.addEventListener('DOMContentLoaded', () => {
    if (!window.maplibregl || !window.kazanMap) {
      mapLoading.hidden = true;
      showMessage('Не удалось запустить карту. Обновите страницу или проверьте подключение.');
      return;
    }

    if (window.kazanMap.map.loaded()) {
      mapLoading.hidden = true;
    }

    const params = new URLSearchParams(window.location.search);
    const radius = Number(params.get('radius'));
    if (radius >= 500 && radius <= 2000 && radius % 50 === 0) {
      const slider = document.getElementById('radius-slider');
      slider.value = String(radius);
      slider.dispatchEvent(new Event('input', { bubbles: true }));
    }

    const lat = Number(params.get('lat'));
    const lng = Number(params.get('lng'));
    if (params.has('lat') && params.has('lng') && !window.kazanMap.setPoint(lat, lng)) {
      showMessage('Точка из ссылки находится за пределами Казани.');
    }
  });
})();
