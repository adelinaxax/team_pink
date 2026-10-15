(() => {
  const addressForm = document.getElementById('address-search');
  const addressInput = document.getElementById('address-query');
  const coordinateForm = document.getElementById('coordinates-search');
  const latitudeInput = document.getElementById('latitude-input');
  const longitudeInput = document.getElementById('longitude-input');
  const status = document.getElementById('search-status');
  const addressButton = addressForm.querySelector('button');

  function setStatus(message, isError = false) {
    status.textContent = message;
    status.classList.toggle('is-error', isError);
  }

  function selectPoint(lat, lng) {
    if (!Number.isFinite(lat) || !Number.isFinite(lng) || !window.kazanMap.setPoint(lat, lng)) {
      window.dispatchEvent(new CustomEvent('analysispointinvalid'));
      setStatus('Укажите координаты в пределах Казани.', true);
      return false;
    }
    setStatus('Точка установлена на карте.');
    return true;
  }

  coordinateForm.addEventListener('submit', (event) => {
    event.preventDefault();
    selectPoint(Number(latitudeInput.value), Number(longitudeInput.value));
  });

  addressForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const query = addressInput.value.trim();
    if (!query) {
      setStatus('Введите адрес или название места.', true);
      addressInput.focus();
      return;
    }

    addressButton.disabled = true;
    setStatus('Ищем адрес…');
    try {
      const params = new URLSearchParams({
        q: `${query}, Казань, Россия`,
        format: 'jsonv2',
        limit: '1',
        countrycodes: 'ru',
        viewbox: '48.85,56.02,49.55,55.55',
        bounded: '1'
      });
      const response = await fetch(`https://nominatim.openstreetmap.org/search?${params}`, {
        headers: { Accept: 'application/json' }
      });
      if (!response.ok) throw new Error(`Сервис поиска вернул ошибку ${response.status}`);
      const results = await response.json();
      if (!results.length) {
        setStatus('Адрес не найден. Попробуйте уточнить запрос.', true);
        return;
      }
      const result = results[0];
      selectPoint(Number(result.lat), Number(result.lon));
    } catch (error) {
      setStatus(`Не удалось выполнить поиск: ${error.message}`, true);
    } finally {
      addressButton.disabled = false;
    }
  });
})();
