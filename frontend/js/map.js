(() => {
  const settings = window.APP_CONFIG.map;
  const map = new maplibregl.Map({
    container: 'map',
    style: settings.baseMaps.positron.style,
    center: settings.center,
    zoom: settings.initialZoom,
    minZoom: settings.minZoom,
    maxZoom: settings.maxZoom,
    maxBounds: settings.bounds,
    attributionControl: { compact: true }
  });

  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');

  const earthRadius = 6_371_000;
  const circleSourceId = 'analysis-radius';
  const accentColor = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim();
  const accentDarkColor = getComputedStyle(document.documentElement).getPropertyValue('--accent-dark').trim();
  const objectMarkers = new Map();
  let analysisMarker = null;
  let analysisPoint = null;
  let activeRadius = 1000;
  let activePopup = null;
  let mapLoaded = false;
  let mapErrorReported = false;
  let objectsVisible = true;
  let radiusVisible = true;

  function publishPoint(lngLat) {
    analysisPoint = { lat: lngLat.lat, lng: lngLat.lng };
    updateRadiusCircle();
    window.dispatchEvent(new CustomEvent('analysispointchange', { detail: analysisPoint }));
  }

  function isWithinBounds(lat, lng) {
    const [[west, south], [east, north]] = settings.bounds;
    return Number.isFinite(lat) && Number.isFinite(lng)
      && lat >= south && lat <= north && lng >= west && lng <= east;
  }

  function setPoint(lat, lng, shouldPan = true) {
    if (!isWithinBounds(lat, lng)) return false;

    const lngLat = { lat, lng };
    if (!analysisMarker) {
      const element = document.createElement('div');
      element.className = 'analysis-marker';
      element.setAttribute('aria-label', 'Точка анализа; перетащите, чтобы изменить');
      analysisMarker = new maplibregl.Marker({ element, draggable: true, anchor: 'bottom' })
        .setLngLat([lng, lat])
        .addTo(map);
      analysisMarker.on('dragend', () => {
        const draggedPoint = analysisMarker.getLngLat();
        if (!isWithinBounds(draggedPoint.lat, draggedPoint.lng)) {
          analysisMarker.setLngLat([analysisPoint.lng, analysisPoint.lat]);
          window.dispatchEvent(new CustomEvent('analysispointinvalid'));
          return;
        }
        publishPoint(draggedPoint);
      });
    } else {
      analysisMarker.setLngLat([lng, lat]);
    }

    publishPoint(lngLat);
    if (shouldPan) map.easeTo({ center: [lng, lat], duration: 500 });
    return true;
  }

  function makeCircle(center, radius, steps = 64) {
    const latitude = center.lat * Math.PI / 180;
    const longitude = center.lng * Math.PI / 180;
    const angularDistance = radius / earthRadius;
    const coordinates = [];

    for (let index = 0; index <= steps; index += 1) {
      const bearing = 2 * Math.PI * index / steps;
      const destinationLatitude = Math.asin(
        Math.sin(latitude) * Math.cos(angularDistance)
          + Math.cos(latitude) * Math.sin(angularDistance) * Math.cos(bearing)
      );
      const destinationLongitude = longitude + Math.atan2(
        Math.sin(bearing) * Math.sin(angularDistance) * Math.cos(latitude),
        Math.cos(angularDistance) - Math.sin(latitude) * Math.sin(destinationLatitude)
      );
      coordinates.push([destinationLongitude * 180 / Math.PI, destinationLatitude * 180 / Math.PI]);
    }

    return {
      type: 'Feature',
      properties: {},
      geometry: { type: 'Polygon', coordinates: [coordinates] }
    };
  }

  function updateRadiusCircle() {
    const source = map.getSource(circleSourceId);
    if (source && analysisPoint) source.setData(makeCircle(analysisPoint, activeRadius));
  }

  function addAnalysisLayers() {
    if (!map.getSource(circleSourceId)) {
      map.addSource(circleSourceId, {
        type: 'geojson',
        data: analysisPoint
          ? makeCircle(analysisPoint, activeRadius)
          : { type: 'FeatureCollection', features: [] }
      });
    }
    if (!map.getLayer('analysis-radius-fill')) {
      map.addLayer({
        id: 'analysis-radius-fill',
        type: 'fill',
        source: circleSourceId,
        layout: { visibility: radiusVisible ? 'visible' : 'none' },
        paint: { 'fill-color': accentColor, 'fill-opacity': 0.14 }
      });
    }
    if (!map.getLayer('analysis-radius-outline')) {
      map.addLayer({
        id: 'analysis-radius-outline',
        type: 'line',
        source: circleSourceId,
        layout: { visibility: radiusVisible ? 'visible' : 'none' },
        paint: { 'line-color': accentDarkColor, 'line-width': 2, 'line-opacity': 0.9 }
      });
    }
    updateRadiusCircle();
  }

  function setRadiusVisible(visible) {
    radiusVisible = visible;
    ['analysis-radius-fill', 'analysis-radius-outline'].forEach((layerId) => {
      if (map.getLayer(layerId)) {
        map.setLayoutProperty(layerId, 'visibility', visible ? 'visible' : 'none');
      }
    });
  }

  function setObjectsVisible(visible) {
    objectsVisible = visible;
    objectMarkers.forEach(({ marker, popup }) => {
      if (visible) {
        if (!marker.getElement().isConnected) marker.addTo(map);
      } else {
        if (activePopup === popup) {
          popup.remove();
          activePopup = null;
        }
        marker.remove();
      }
    });
  }

  function createPopupContent(object) {
    const content = document.createElement('div');
    content.className = 'object-popup';
    const name = document.createElement('strong');
    name.textContent = object.name;
    const address = document.createElement('p');
    address.textContent = object.address;
    const details = document.createElement('span');
    const price = object.price === null || object.price === undefined || object.price === ''
      ? '—'
      : typeof object.price === 'number'
        ? `${new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 }).format(object.price)} ₽/м²`
        : String(object.price);
    const salesPace = object.sales_pace === null || object.sales_pace === undefined || object.sales_pace === ''
      ? '—'
      : String(object.sales_pace);
    details.textContent = `Цена за м²: ${price} · Темп продаж: ${salesPace} · демо-данные`;
    content.append(name, address, details);
    return content;
  }

  function showObjects(objects) {
    const visibleIds = new Set(objects.map((object) => object.id));
    objectMarkers.forEach(({ marker, popup }, id) => {
      if (!visibleIds.has(id)) {
        if (activePopup === popup) activePopup = null;
        popup.remove();
        marker.remove();
        objectMarkers.delete(id);
      }
    });

    objects.forEach((object, index) => {
      const number = object.number ?? index + 1;
      if (objectMarkers.has(object.id)) {
        const existing = objectMarkers.get(object.id);
        existing.element.textContent = String(number);
        existing.element.setAttribute('aria-label', `${number}. ${object.name}`);
        existing.marker.setLngLat([object.lng, object.lat]);
        if (objectsVisible && !existing.marker.getElement().isConnected) existing.marker.addTo(map);
        if (!objectsVisible) existing.marker.remove();
        return;
      }
      // Обёртка нужна, чтобы CSS не трогал элемент, которым управляет MapLibre:
      // он сам ставит на него transform, и любые transition/position/transform из CSS
      // заставляют маркер "плыть" или прыгать при движении карты.
      const holder = document.createElement('div');
      holder.style.display = 'flex';
      const element = document.createElement('button');
      element.type = 'button';
      element.className = 'object-marker';
      element.textContent = String(number);
      element.title = object.name;
      element.setAttribute('aria-label', `${number}. ${object.name}`);
      holder.append(element);
      const popup = new maplibregl.Popup({ closeButton: false, offset: 18 })
        .setDOMContent(createPopupContent(object));
      const marker = new maplibregl.Marker({ element: holder, anchor: 'bottom' })
        .setLngLat([object.lng, object.lat]);
      if (objectsVisible) marker.addTo(map);
      element.addEventListener('click', (event) => {
        event.stopPropagation();
        openObject(object.id);
      });
      element.addEventListener('mouseenter', () => {
        window.dispatchEvent(new CustomEvent('objectmarkerfocus', { detail: { id: object.id } }));
      });
      element.addEventListener('mouseleave', () => {
        window.dispatchEvent(new CustomEvent('objectmarkerfocus', { detail: { id: null } }));
      });
      objectMarkers.set(object.id, { marker, popup, element, object });
    });
  }

  function openObject(id) {
    const objectMarker = objectMarkers.get(id);
    if (!objectMarker) return;
    if (activePopup && activePopup !== objectMarker.popup) activePopup.remove();
    activePopup = objectMarker.popup;
    activePopup.setLngLat([objectMarker.object.lng, objectMarker.object.lat]).addTo(map);
    map.easeTo({ center: [objectMarker.object.lng, objectMarker.object.lat], duration: 550 });
  }

  // Только русские подписи. Стиль Positron по умолчанию печатает рядом латиницу
  // («Kazan / Казань»), здесь она заменяется на name:ru (запасной вариант — name).
  // Номера дорог (ref) не трогаем: у них другое выражение без name:latin.
  function useRussianLabels() {
    map.getStyle().layers.forEach((layer) => {
      if (layer.type !== 'symbol') return;
      const textField = layer.layout && layer.layout['text-field'];
      if (!textField || !JSON.stringify(textField).includes('name:latin')) return;
      map.setLayoutProperty(layer.id, 'text-field', ['coalesce', ['get', 'name:ru'], ['get', 'name']]);
    });
  }

  map.on('style.load', () => {
    // Чтобы вернуть двойные подписи (Kazan / Казань), закомментируй следующую строку:
    useRussianLabels();
    addAnalysisLayers();
  });

  map.on('click', (event) => {
    // Клик по домику или попапу не должен переставлять точку анализа.
    if (event.originalEvent.target.closest('.maplibregl-marker, .maplibregl-popup')) return;
    if (!setPoint(event.lngLat.lat, event.lngLat.lng, false)) {
      window.dispatchEvent(new CustomEvent('analysispointinvalid'));
    }
  });
  map.once('load', () => {
    mapLoaded = true;
    window.dispatchEvent(new CustomEvent('mapready'));
  });
  map.on('error', (event) => {
    if (!mapLoaded && !event.sourceId && !event.tile && event.error && !mapErrorReported) {
      mapErrorReported = true;
      console.error('Не удалось загрузить стиль карты:', event.error);
      window.dispatchEvent(new CustomEvent('maploaderror'));
    }
  });
  window.setTimeout(() => {
    if (!mapLoaded && !mapErrorReported) {
      mapErrorReported = true;
      window.dispatchEvent(new CustomEvent('maploaderror'));
    }
  }, 25_000);

  window.kazanMap = {
    map,
    setPoint,
    resetPoint() {
      if (!analysisPoint) return;
      analysisMarker?.remove();
      analysisMarker = null;
      analysisPoint = null;
      activePopup?.remove();
      activePopup = null;
      const source = map.getSource(circleSourceId);
      source?.setData({ type: 'FeatureCollection', features: [] });
      window.dispatchEvent(new CustomEvent('analysispointreset'));
    },
    setRadius(radius) {
      activeRadius = radius;
      updateRadiusCircle();
    },
    setBaseMap(baseMapId) {
      const baseMap = settings.baseMaps[baseMapId];
      if (!baseMap) return false;
      map.setStyle(baseMap.style, { diff: false });
      return true;
    },
    setObjectsVisible,
    setRadiusVisible,
    showObjects,
    highlightObject(id) {
      objectMarkers.forEach(({ element }, markerId) => {
        element.classList.toggle('is-highlighted', markerId === id);
      });
    },
    openObject(id) {
      openObject(id);
    }
  };

  window.addEventListener('analysisradiuschange', (event) => {
    window.kazanMap.setRadius(event.detail.radius);
  });

  const basemapControl = document.querySelector('.basemap-control');
  const basemapToggle = document.getElementById('basemap-toggle');
  const basemapMenu = document.getElementById('basemap-menu');
  const basemapSelect = document.getElementById('basemap-select');

  function closeBasemapMenu() {
    basemapMenu.hidden = true;
    basemapToggle.setAttribute('aria-expanded', 'false');
  }

  basemapToggle.addEventListener('click', () => {
    const isExpanded = basemapToggle.getAttribute('aria-expanded') === 'true';
    basemapMenu.hidden = isExpanded;
    basemapToggle.setAttribute('aria-expanded', String(!isExpanded));
  });
  basemapSelect.addEventListener('change', (event) => {
    window.kazanMap.setBaseMap(event.target.value);
    closeBasemapMenu();
  });
  document.addEventListener('pointerdown', (event) => {
    if (!basemapControl.contains(event.target)) closeBasemapMenu();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !basemapMenu.hidden) {
      closeBasemapMenu();
      basemapToggle.focus();
    }
  });
})();