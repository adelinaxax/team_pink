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
  const objectSourceId = 'map-objects';
  const objectLayerId = 'map-object-points';
  const clusterLayerId = 'map-object-clusters';
  const clusterCountLayerId = 'map-object-cluster-count';
  let accentColor = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim();
  let accentDarkColor = getComputedStyle(document.documentElement).getPropertyValue('--accent-dark').trim();
  const objectsById = new Map();
  let mapObjects = [];
  let analysisMarker = null;
  let analysisPoint = null;
  let activeRadius = 1000;
  let activePopup = null;
  let activePopupObjectId = null;
  let activePopupMode = null;
  let highlightedObjectId = null;
  let pointerObjectId = null;
  let hoverCloseTimer = null;
  let pointerOverPopup = false;
  let mapLoaded = false;
  let styleReady = false;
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
      element.addEventListener('click', () => {
        window.dispatchEvent(new CustomEvent('objectmarkerselect', { detail: { id: null } }));
      });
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
    if (!fitRadiusInView() && shouldPan) map.easeTo({ center: [lng, lat], duration: 500 });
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

  function fitRadiusInView() {
    if (!analysisPoint || activeRadius < 3000 || !map.loaded()) return;
    const coordinates = makeCircle(analysisPoint, activeRadius).geometry.coordinates[0];
    const bounds = coordinates.reduce(
      (box, coordinate) => box.extend(coordinate),
      new maplibregl.LngLatBounds(coordinates[0], coordinates[0])
    );
    const view = map.getBounds();
    if (view.contains(bounds.getSouthWest()) && view.contains(bounds.getNorthEast())) return false;
    map.fitBounds(bounds, { padding: 48, duration: 500, maxZoom: map.getZoom() });
    return true;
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
        paint: { 'fill-color': accentColor, 'fill-opacity': 0.06 }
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
    [objectLayerId, clusterLayerId, clusterCountLayerId].forEach((layerId) => {
      if (map.getLayer(layerId)) {
        map.setLayoutProperty(layerId, 'visibility', visible ? 'visible' : 'none');
      }
    });
    if (!visible) closeActivePopup();
  }

  function closeActivePopup() {
    window.clearTimeout(hoverCloseTimer);
    pointerOverPopup = false;
    activePopup?.remove();
    activePopup = null;
    activePopupObjectId = null;
    activePopupMode = null;
  }

  function createPopupContent(object) {
    const content = document.createElement('div');
    content.className = 'object-popup';
    const name = document.createElement('strong');
    name.className = 'object-popup-title';
    name.textContent = `${object.name || `Объект №${object.id}`} (ID: ${object.id})`;
    const address = document.createElement('p');
    address.className = 'object-popup-address';
    address.textContent = object.address || 'Адрес не указан';

    content.append(
      window.ObjectMedia.create(object.image_url, name.textContent, 'object-popup-media'),
      name,
      address
    );
    const meta = document.createElement('div');
    meta.className = 'object-popup-meta';
    if (Number.isFinite(object.distance_m)) {
      const distance = document.createElement('span');
      distance.className = 'object-popup-distance';
      distance.textContent = `${Math.round(object.distance_m)} м от точки`;
      meta.append(distance);
    }

    const details = [];
    if (object.site_status) details.push(['Статус', object.site_status]);
    if (object.ready_date) details.push(['Дата ввода / план', object.ready_date]);
    if (object.price) details.push(['Цена за м²', `~${object.price.toLocaleString('ru-RU')} ₽`]);
    if (object.sales_pace) details.push(['Темп продаж', `${object.sales_pace} ДДУ/мес.`]);

    details.forEach(([label, value]) => {
      const detail = document.createElement('span');
      detail.className = 'object-popup-detail';
      const detailLabel = document.createElement('span');
      detailLabel.className = 'object-popup-detail-label';
      detailLabel.textContent = label;
      const detailValue = document.createElement('strong');
      detailValue.className = 'object-popup-detail-value';
      detailValue.textContent = value;
      detail.append(detailLabel, detailValue);
      meta.append(detail);
    });

    if (meta.childElementCount) {
      content.append(meta);
    }
    return content;
  }

  function showObjects(objects) {
    mapObjects = objects;
    objectsById.clear();
    objects.forEach((object) => objectsById.set(String(object.id), object));
    if (activePopupObjectId && !objectsById.has(activePopupObjectId)) closeActivePopup();

    if (!objects.length) {
      removeObjectLayers();
      return;
    }

    const source = map.getSource(objectSourceId);
    if (source) source.setData(makeObjectsFeatureCollection(objects));
    else if (styleReady && mapLoaded) addObjectLayers();
  }

  function openObject(id) {
    const object = objectsById.get(String(id));
    if (!object) return;
    if (activePopupObjectId === String(id) && activePopupMode === 'hover') {
      window.clearTimeout(hoverCloseTimer);
      activePopupMode = 'pinned';
      map.easeTo({ center: [object.lng, object.lat], duration: 550 });
      return;
    }
    if (activePopupObjectId === String(id) && activePopupMode === 'pinned') {
      window.clearTimeout(hoverCloseTimer);
      activePopupMode = 'hover';
      if (pointerObjectId !== String(id)) scheduleHoverPopupClose();
      map.easeTo({ center: [object.lng, object.lat], duration: 550 });
      return;
    }
    closeActivePopup();
    showObjectPopup(object, 'pinned');
    map.easeTo({ center: [object.lng, object.lat], duration: 550 });
  }

  function showObjectPopup(object, mode) {
    closeActivePopup();
    activePopupObjectId = String(object.id);
    activePopupMode = mode;
    activePopup = new maplibregl.Popup({
      closeButton: false,
      closeOnClick: false,
      closeOnMove: false,
      offset: 14,
      maxWidth: '300px',
      className: 'object-hover-popup'
    })
      .setDOMContent(createPopupContent(object))
      .setLngLat([object.lng, object.lat])
      .addTo(map);

    const popupElement = activePopup.getElement();
    popupElement.addEventListener('mouseenter', () => {
      pointerOverPopup = true;
      window.clearTimeout(hoverCloseTimer);
    });
    popupElement.addEventListener('mouseleave', () => {
      pointerOverPopup = false;
      scheduleHoverPopupClose();
    });
  }

  function scheduleHoverPopupClose() {
    window.clearTimeout(hoverCloseTimer);
    if (activePopupMode !== 'hover' || pointerOverPopup) return;
    hoverCloseTimer = window.setTimeout(() => {
      if (activePopupMode === 'hover' && !pointerOverPopup) closeActivePopup();
    }, 180);
  }

  function showHoverPopup(id) {
    if (activePopupMode === 'pinned') return;
    const object = objectsById.get(String(id));
    if (!object) return;
    if (activePopupObjectId === String(id) && activePopupMode === 'hover') {
      window.clearTimeout(hoverCloseTimer);
      return;
    }
    showObjectPopup(object, 'hover');
  }

  function makeObjectsFeatureCollection(objects) {
    return {
      type: 'FeatureCollection',
      features: objects.map((object) => ({
        type: 'Feature',
        properties: { objectId: String(object.id) },
        geometry: {
          type: 'Point',
          coordinates: [object.lng, object.lat]
        }
      }))
    };
  }

  function addObjectLayers() {
    if (!map.getSource(objectSourceId)) {
      map.addSource(objectSourceId, {
        type: 'geojson',
        data: makeObjectsFeatureCollection(mapObjects),
        cluster: true,
        clusterRadius: 48,
        clusterMaxZoom: 17
      });
    }

    if (!map.getLayer(clusterLayerId)) {
      map.addLayer({
        id: clusterLayerId,
        type: 'circle',
        source: objectSourceId,
        filter: ['has', 'point_count'],
        layout: { visibility: objectsVisible ? 'visible' : 'none' },
        paint: {
          'circle-color': accentDarkColor,
          'circle-radius': ['step', ['get', 'point_count'], 16, 10, 19, 30, 23, 75, 28],
          'circle-stroke-color': '#fff',
          'circle-stroke-width': 2
        }
      });
    }

    if (!map.getLayer(clusterCountLayerId)) {
      map.addLayer({
        id: clusterCountLayerId,
        type: 'symbol',
        source: objectSourceId,
        filter: ['has', 'point_count'],
        layout: {
          visibility: objectsVisible ? 'visible' : 'none',
          'text-field': ['get', 'point_count_abbreviated'],
          'text-font': ['Noto Sans Bold'],
          'text-size': 12
        },
        paint: { 'text-color': '#fff' }
      });
    }

    if (!map.getLayer(objectLayerId)) {
      map.addLayer({
        id: objectLayerId,
        type: 'circle',
        source: objectSourceId,
        filter: ['!', ['has', 'point_count']],
        layout: { visibility: objectsVisible ? 'visible' : 'none' },
        paint: {
          'circle-color': accentDarkColor,
          'circle-radius': 8,
          'circle-stroke-color': '#fff',
          'circle-stroke-width': 2
        }
      });
    }
    updateObjectHighlight();
  }

  function removeObjectLayers() {
    [clusterCountLayerId, clusterLayerId, objectLayerId].forEach((layerId) => {
      if (map.getLayer(layerId)) map.removeLayer(layerId);
    });
    if (map.getSource(objectSourceId)) map.removeSource(objectSourceId);
  }

  function updateObjectHighlight() {
    if (!map.getLayer(objectLayerId)) return;
    map.setPaintProperty(
      objectLayerId,
      'circle-color',
      highlightedObjectId
        ? ['match', ['get', 'objectId'], highlightedObjectId, accentColor, accentDarkColor]
        : accentDarkColor
    );
    map.setPaintProperty(
      objectLayerId,
      'circle-radius',
      highlightedObjectId
        ? ['match', ['get', 'objectId'], highlightedObjectId, 10, 8]
        : 8
    );
  }

  function updateThemeColors() {
    const styles = getComputedStyle(document.documentElement);
    accentColor = styles.getPropertyValue('--accent').trim();
    accentDarkColor = styles.getPropertyValue('--accent-dark').trim();

    if (map.getLayer('analysis-radius-fill')) {
      map.setPaintProperty('analysis-radius-fill', 'fill-color', accentColor);
    }
    if (map.getLayer('analysis-radius-outline')) {
      map.setPaintProperty('analysis-radius-outline', 'line-color', accentDarkColor);
    }
    if (map.getLayer(clusterLayerId)) {
      map.setPaintProperty(clusterLayerId, 'circle-color', accentDarkColor);
    }
    if (map.getLayer(objectLayerId)) updateObjectHighlight();
  }

  function setHighlightedObject(id) {
    highlightedObjectId = id == null ? null : String(id);
    updateObjectHighlight();
  }

  window.addEventListener('themechange', updateThemeColors);

  function featureAtPoint(event) {
    if (!objectsVisible || !map.getLayer(clusterLayerId) || !map.getLayer(objectLayerId)) return null;
    return map.queryRenderedFeatures(event.point, {
      layers: [clusterLayerId, objectLayerId]
    })[0] || null;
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
    styleReady = true;
    // Чтобы вернуть двойные подписи (Kazan / Казань), закомментируй следующую строку:
    useRussianLabels();
    addAnalysisLayers();
    if (mapLoaded && mapObjects.length) addObjectLayers();
  });

  map.on('click', (event) => {
    if (event.originalEvent.target.closest('.maplibregl-marker, .maplibregl-popup')) return;
    const feature = featureAtPoint(event);
    if (feature) {
      if (feature.properties.cluster_id !== undefined) {
        window.dispatchEvent(new CustomEvent('objectmarkerselect', { detail: { id: null } }));
        closeActivePopup();
        const source = map.getSource(objectSourceId);
        source.getClusterExpansionZoom(feature.properties.cluster_id)
          .then((zoom) => map.easeTo({ center: feature.geometry.coordinates, zoom }))
          .catch((error) => console.error('Не удалось приблизить группу объектов:', error));
      } else {
        window.dispatchEvent(new CustomEvent('objectmarkerselect', {
          detail: { id: String(feature.properties.objectId) }
        }));
        openObject(feature.properties.objectId);
      }
      return;
    }
    window.dispatchEvent(new CustomEvent('objectmarkerselect', { detail: { id: null } }));
    closeActivePopup();
    if (!setPoint(event.lngLat.lat, event.lngLat.lng, false)) {
      window.dispatchEvent(new CustomEvent('analysispointinvalid'));
    }
  });
  map.on('mousemove', (event) => {
    const feature = featureAtPoint(event);
    map.getCanvas().style.cursor = feature ? 'pointer' : '';
    const hoveredObjectId = feature && feature.properties.cluster_id === undefined
      ? feature.properties.objectId
      : null;
    pointerObjectId = hoveredObjectId === null ? null : String(hoveredObjectId);
    if (hoveredObjectId !== null) showHoverPopup(hoveredObjectId);
    else scheduleHoverPopupClose();
    if (String(hoveredObjectId) !== String(highlightedObjectId)) {
      setHighlightedObject(hoveredObjectId);
      window.dispatchEvent(new CustomEvent('objectmarkerfocus', { detail: { id: hoveredObjectId } }));
    }
  });
  map.on('mouseleave', () => {
    map.getCanvas().style.cursor = '';
    pointerObjectId = null;
    scheduleHoverPopupClose();
    if (highlightedObjectId !== null) {
      setHighlightedObject(null);
      window.dispatchEvent(new CustomEvent('objectmarkerfocus', { detail: { id: null } }));
    }
  });
  map.once('load', () => {
    mapLoaded = true;
    if (mapObjects.length) addObjectLayers();
    window.dispatchEvent(new CustomEvent('mapready'));
    fitRadiusInView();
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
      activePopupObjectId = null;
      activePopupMode = null;
      const source = map.getSource(circleSourceId);
      source?.setData({ type: 'FeatureCollection', features: [] });
      window.dispatchEvent(new CustomEvent('analysispointreset'));
    },
    setRadius(radius) {
      activeRadius = radius;
      updateRadiusCircle();
      fitRadiusInView();
    },
    setBaseMap(baseMapId) {
      const baseMap = settings.baseMaps[baseMapId];
      if (!baseMap) return false;
      styleReady = false;
      map.setStyle(baseMap.style, { diff: false });
      return true;
    },
    setObjectsVisible,
    setRadiusVisible,
    showObjects,
    highlightObject: setHighlightedObject,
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