window.APP_CONFIG = Object.freeze({
  map: {
    center: [49.1064, 55.7961],
    initialZoom: 12,
    minZoom: 10,
    maxZoom: 18,
    // Approximate Kazan city bounds; MapLibre coordinates are [longitude, latitude].
    bounds: [[48.85, 55.55], [49.55, 56.02]],
    baseMaps: {
      positron: { label: 'Светлая схема', style: 'https://tiles.openfreemap.org/styles/positron' },
      bright: { label: 'Цветная схема', style: 'https://tiles.openfreemap.org/styles/bright' },
      liberty: { label: 'Детальная схема', style: 'https://tiles.openfreemap.org/styles/liberty' },
      satellite: {
        label: 'Спутник',
        style: {
          version: 8,
          glyphs: 'https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf',
          sources: {
            imagery: {
              type: 'raster',
              tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'],
              tileSize: 256,
              attribution: 'Imagery © Esri, Maxar, Earthstar Geographics, and the GIS User Community'
            }
          },
          layers: [{ id: 'imagery', type: 'raster', source: 'imagery', minzoom: 0, maxzoom: 19 }]
        }
      }
    }
  }
});
