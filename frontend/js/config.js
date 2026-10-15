window.APP_CONFIG = Object.freeze({
  map: {
    center: [49.1064, 55.7961],
    initialZoom: 12,
    minZoom: 10,
    maxZoom: 18,
    // Approximate Kazan city bounds; MapLibre coordinates are [longitude, latitude].
    bounds: [[48.85, 55.55], [49.55, 56.02]],
    styleUrl: 'https://tiles.openfreemap.org/styles/positron'
  }
});
