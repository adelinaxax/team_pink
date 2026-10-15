(() => {
  const settings = window.APP_CONFIG.map;
  const map = new maplibregl.Map({
    container: 'map',
    style: settings.styleUrl,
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
  const objectMarkers = new Map();
  let analysisMarker = null;
  let analysisPoint = null;
  let activeRadius = 750;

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

  function createPopupContent(object) {
    const content = document.createElement('div');
    content.className = 'object-popup';
    const name = document.createElement('strong');
    name.textContent = object.name;
    const address = document.createElement('p');
    address.textContent = object.address;
    const details = document.createElement('span');
    details.textContent = 'Цена: — · Темп продаж: —';
    content.append(name, address, details);
    return content;
  }

  function showObjects(objects) {
    const visibleIds = new Set(objects.map((object) => object.id));
    objectMarkers.forEach(({ marker, popup }, id) => {
      if (!visibleIds.has(id)) {
        popup.remove();
        marker.remove();
        objectMarkers.delete(id);
      }
    });

    objects.forEach((object) => {
      if (objectMarkers.has(object.id)) return;
      const element = document.createElement('button');
      element.type = 'button';
      element.className = 'object-marker';
      element.textContent = '⌂';
      element.title = object.name;
      element.setAttribute('aria-label', object.name);
      const popup = new maplibregl.Popup({ closeButton: false, offset: 18 })
        .setDOMContent(createPopupContent(object));
      const marker = new maplibregl.Marker({ element, anchor: 'bottom' })
        .setLngLat([object.lng, object.lat])
        .setPopup(popup)
        .addTo(map);
      element.addEventListener('mouseenter', () => {
        window.dispatchEvent(new CustomEvent('objectmarkerfocus', { detail: { id: object.id } }));
      });
      element.addEventListener('mouseleave', () => {
        window.dispatchEvent(new CustomEvent('objectmarkerfocus', { detail: { id: null } }));
      });
      objectMarkers.set(object.id, { marker, popup, element });
    });
  }

  map.on('load', () => {
    map.addSource(circleSourceId, {
      type: 'geojson',
      data: { type: 'FeatureCollection', features: [] }
    });
    map.addLayer({
      id: 'analysis-radius-fill',
      type: 'fill',
      source: circleSourceId,
      paint: { 'fill-color': '#e76f51', 'fill-opacity': 0.11 }
    });
    map.addLayer({
      id: 'analysis-radius-outline',
      type: 'line',
      source: circleSourceId,
      paint: { 'line-color': '#e76f51', 'line-width': 2, 'line-opacity': 0.8 }
    });
    updateRadiusCircle();
  });

  map.on('click', (event) => {
    if (!setPoint(event.lngLat.lat, event.lngLat.lng, false)) {
      window.dispatchEvent(new CustomEvent('analysispointinvalid'));
    }
  });
  map.on('error', (event) => {
    if (event.error) {
      console.error('Ошибка загрузки карты:', event.error);
      window.dispatchEvent(new CustomEvent('maploaderror'));
    }
  });

  map.once('load', () => window.dispatchEvent(new CustomEvent('mapready')));

  window.kazanMap = {
    map,
    setPoint,
    setRadius(radius) {
      activeRadius = radius;
      updateRadiusCircle();
    },
    showObjects,
    highlightObject(id) {
      objectMarkers.forEach(({ element }, markerId) => {
        element.classList.toggle('is-highlighted', markerId === id);
      });
    },
    openObject(id) {
      objectMarkers.get(id)?.marker.togglePopup();
    }
  };

  window.addEventListener('analysisradiuschange', (event) => {
    window.kazanMap.setRadius(event.detail.radius);
  });
})();
