(() => {
  const coordinates = document.getElementById('point-coordinates');
  const mapMessage = document.getElementById('map-message');
  const mapLoading = document.getElementById('map-loading');
  let messageTimer;

  function showMessage(text) {
    mapMessage.textContent = text;
    mapMessage.hidden = false;
    window.clearTimeout(messageTimer);
    messageTimer = window.setTimeout(() => { mapMessage.hidden = true; }, 2600);
  }

  window.addEventListener('analysispointchange', (event) => {
    const { lat, lng } = event.detail;
    coordinates.textContent = `${lat.toFixed(5)}, ${lng.toFixed(5)}`;
    mapMessage.hidden = true;
    updateUrl({ lat, lng });
  });

  function updateUrl(values) {
    const url = new URL(window.location.href);
    Object.entries(values).forEach(([key, value]) => url.searchParams.set(key, String(value)));
    window.history.replaceState({}, '', url);
  }

  window.addEventListener('maploaderror', () => {
    mapLoading.hidden = true;
    showMessage('Не удалось загрузить карту. Проверьте подключение к интернету.');
  });

  window.addEventListener('mapready', () => {
    mapLoading.hidden = true;
  });

  window.addEventListener('analysisradiuschange', (event) => {
    updateUrl({ radius: event.detail.radius });
  });

  window.addEventListener('DOMContentLoaded', () => {
    const mapElement = document.getElementById('map');
    if (!window.maplibregl || !window.kazanMap) {
      mapLoading.hidden = true;
      mapElement.innerHTML = '<div style="padding:24px;color:#7a3e32">Не удалось загрузить карту. Проверьте подключение к интернету и обновите страницу.</div>';
      return;
    }

    const params = new URLSearchParams(window.location.search);
    const radius = Number(params.get('radius'));
    if ([500, 550, 600, 650, 700, 750, 800, 850, 900, 950, 1000].includes(radius)) {
      const slider = document.getElementById('radius-slider');
      slider.value = String(radius);
      slider.dispatchEvent(new Event('input', { bubbles: true }));
    }
    const lat = Number(params.get('lat'));
    const lng = Number(params.get('lng'));
    if (params.has('lat') && params.has('lng')) {
      if (!window.kazanMap.setPoint(lat, lng)) {
        showMessage('Точка из ссылки находится за пределами Казани.');
      }
    }
  });

  window.addEventListener('analysispointinvalid', () => {
    showMessage('Точка должна находиться в пределах Казани.');
  });
})();
