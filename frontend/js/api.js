(() => {
  const ADDRESS_PREFIXES_TO_DROP = [
    /^\d{6}$/,
    /^(?:российская\s+федерация|россия|рф)$/i,
    /^(?:респ(?:\.\s*|\s+|ублика\s+)татарстан(?:\s*\(\s*(?:татарстан|рт)\s*\))?|татарстан\s+респ(?:\.|ублика)?|рт)$/i,
    /^(?:г\.?\s*о\.?|городской\s+округ|м\.?\s*о\.?|муниципальное\s+образование)[\s.,«"']+.*казан[ьи][\s.»"'”]*$/i,
    /^(?:г\.\s*|г\s+|город\s+)?казань$/i,
  ];

  const STATUS_LABELS = {
    'сданные': 'Сдан',
    'строящиеся': 'Строится',
  };

  function formatAddress(address) {
    if (typeof address !== 'string' || !address.trim()) return address;

    const parts = address
      .split(',')
      .map((part) => part.trim())
      .filter(Boolean);

    while (
      parts.length > 1
      && ADDRESS_PREFIXES_TO_DROP.some((pattern) => pattern.test(parts[0]))
    ) {
      parts.shift();
    }

    return parts.join(', ');
  }

  function formatStatus(status) {
    if (typeof status !== 'string') return status;
    const trimmed = status.trim();
    return STATUS_LABELS[trimmed.toLowerCase()] || trimmed;
  }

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
    return objects.map((object) => ({
      ...object,
      address: formatAddress(object.address),
      site_status: formatStatus(object.site_status),
    }));
  }

  window.ObjectsApi = Object.freeze({ getObjects });
})();