(() => {
  async function getObjects({ lat, lng, radius } = {}) {
    const params = new URLSearchParams();
    if (Number.isFinite(lat) && Number.isFinite(lng)) {
      params.set('lat', String(lat));
      params.set('lng', String(lng));
      params.set('radius', String(radius));
    }
    const query = params.size ? `?${params}` : '';
    const response = await fetch(`/api/objects${query}`, {
      headers: { Accept: 'application/json' }
    });
    if (!response.ok) {
      throw new Error(`Сервер вернул ошибку ${response.status}`);
    }
    const objects = await response.json();
    if (!Array.isArray(objects)) {
      throw new Error('Сервер вернул данные в неверном формате');
    }
    return objects;
  }

  window.ObjectsApi = Object.freeze({ getObjects });
})();
