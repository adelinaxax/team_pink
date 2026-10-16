(() => {
  const form = document.getElementById('place-search');
  const input = document.getElementById('place-query');
  const status = document.getElementById('search-status');
  const submitButton = form.querySelector('button');
  const kazanBounds = '48.85,56.02,49.55,55.55';
  const coordinatePattern = /^\s*(-?\d+(?:[.,]\d+)?)\s*,\s*(-?\d+(?:[.,]\d+)?)\s*$/;
  let reverseTimer;
  let reverseController = null;
  let reverseRequestId = 0;
  let inputRevision = 0;

  function setStatus(message, isError = false) {
    status.textContent = message;
    status.hidden = !message;
    status.classList.toggle('is-error', isError);
  }

  function choosePoint(lat, lng) {
    if (!window.kazanMap.setPoint(lat, lng)) {
      setStatus('Точка находится за пределами Казани.', true);
      window.dispatchEvent(new CustomEvent('analysispointinvalid'));
      return false;
    }
    setStatus('Точка выбрана.');
    return true;
  }

  function formatAddress(address, fallback) {
    const street = address.road || address.residential || address.pedestrian
      || address.footway || address.path;
    const houseNumber = address.house_number;
    if (street) {
      const streetName = /^(улица|ул\.?|проспект|пр-т|переулок|пер\.?|бульвар|наб\.?|набережная)\s/i.test(street)
        ? street
        : `ул. ${street}`;
      return houseNumber ? `${streetName}, д. ${houseNumber}` : streetName;
    }

    return fallback;
  }

  function reverseGeocode({ lat, lng }) {
    window.clearTimeout(reverseTimer);
    reverseController?.abort();
    reverseRequestId += 1;
    const requestId = reverseRequestId;
    const revision = inputRevision;
    const fallback = `${lat.toFixed(5)}, ${lng.toFixed(5)}`;
    input.value = fallback;
    setStatus('Определяем адрес…');

    reverseTimer = window.setTimeout(async () => {
      const controller = new AbortController();
      reverseController = controller;
      try {
        const params = new URLSearchParams({
          lat: String(lat),
          lon: String(lng),
          format: 'jsonv2',
          addressdetails: '1',
          zoom: '18',
          'accept-language': 'ru'
        });
        const response = await fetch(`https://nominatim.openstreetmap.org/reverse?${params}`, {
          headers: { Accept: 'application/json' },
          signal: controller.signal
        });
        if (!response.ok) throw new Error(`Ошибка сервиса: ${response.status}`);
        const result = await response.json();
        if (requestId !== reverseRequestId || revision !== inputRevision) return;

        const address = result.address ? formatAddress(result.address, fallback) : fallback;
        input.value = address;
        setStatus('');
      } catch (error) {
        if (error.name === 'AbortError' || requestId !== reverseRequestId) return;
        if (revision === inputRevision) {
          input.value = fallback;
          setStatus('Адрес не определён.');
        }
      }
    }, 1000);
  }

  input.addEventListener('input', () => {
    inputRevision += 1;
    window.clearTimeout(reverseTimer);
    reverseController?.abort();
    reverseRequestId += 1;
    status.hidden = true;
  });

  window.addEventListener('analysispointchange', (event) => {
    reverseGeocode(event.detail);
  });

  window.addEventListener('analysispointreset', () => {
    window.clearTimeout(reverseTimer);
    reverseController?.abort();
    reverseRequestId += 1;
    input.value = '';
    setStatus('');
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const query = input.value.trim();
    if (!query) {
      setStatus('Введите адрес или координаты.', true);
      input.focus();
      return;
    }

    const coordinateMatch = query.match(coordinatePattern);
    if (coordinateMatch) {
      choosePoint(
        Number(coordinateMatch[1].replace(',', '.')),
        Number(coordinateMatch[2].replace(',', '.'))
      );
      return;
    }

    submitButton.disabled = true;
    setStatus('Ищем адрес в Казани…');
    try {
      const params = new URLSearchParams({
        q: `${query}, Казань, Россия`,
        format: 'jsonv2',
        limit: '1',
        countrycodes: 'ru',
        viewbox: kazanBounds,
        bounded: '1'
      });
      const response = await fetch(`https://nominatim.openstreetmap.org/search?${params}`, {
        headers: { Accept: 'application/json' }
      });
      if (!response.ok) throw new Error(`Ошибка сервиса: ${response.status}`);
      const results = await response.json();
      if (!results.length) {
        setStatus('Адрес не определён.', true);
        return;
      }
      choosePoint(Number(results[0].lat), Number(results[0].lon));
    } catch (error) {
      setStatus(`Поиск не выполнен: ${error.message}`, true);
    } finally {
      submitButton.disabled = false;
    }
  });
})();
