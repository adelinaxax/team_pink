// frontend/js/object-stats-overlay.js
(() => {
  const objectEndpoint = (id) => `/api/objects/${encodeURIComponent(id)}/price-stats`;
  const areaEndpoint = (lat, lng, radius) => {
    const params = new URLSearchParams({
      lat: String(lat),
      lng: String(lng),
      radius: String(radius),
    });
    return `/api/area/price-stats?${params}`;
  };

  let overlay = null;
  let titleEl = null;
  let backBtn = null;
  let bodyEl = null;
  let loadingEl = null;
  let errorEl = null;
  let currentController = null;

  let currentMode = null; // 'object' | 'area'
  let currentPoint = null;
  let currentRadius = 1000;
  let areaReloadTimer = null;
  let chartInstances = [];
  let areaInventoryMode = 'count';
  let lastRenderedObjectData = null;
  let lastRenderedAreaData = null;

  function getChartColors() {
    const style = getComputedStyle(document.documentElement);
    const accent = style.getPropertyValue('--accent').trim() || '#d81b60';
    const accentRgb = style.getPropertyValue('--accent-rgb').trim() || '216 27 96';
    const secondary = style.getPropertyValue('--chart-secondary').trim() || '#ef8aae';
    return { accent, accentRgb, secondary };
  }

  function rgba(rgbTriplet, alpha) {
    return `rgb(${rgbTriplet} / ${alpha})`;
  }

  function destroyAllCharts() {
    chartInstances.forEach((chart) => {
      try { chart.destroy(); } catch (_) { /* noop */ }
    });
    chartInstances = [];
  }

  function hasChartSeries(series) {
    return Array.isArray(series) && series.some((v) => v != null && Number.isFinite(Number(v)));
  }

  function getOrCreateChartTooltip(chart) {
    let el = chart.canvas.parentNode.querySelector('.chart-ext-tooltip');
    if (!el) {
      el = document.createElement('div');
      el.className = 'chart-ext-tooltip';
      chart.canvas.parentNode.appendChild(el);
    }
    return el;
  }

  function setChartTooltip(el, title, rows) {
    el.replaceChildren();
    const t = document.createElement('div');
    t.className = 'chart-tt-title';
    t.textContent = title || '';
    el.appendChild(t);
    rows.forEach((r) => {
      const row = document.createElement('div');
      row.className = 'chart-tt-row' + (r.accent ? ' is-accent' : '') + (r.muted ? ' is-muted' : '');
      const l = document.createElement('span');
      l.textContent = r.label || '';
      const v = document.createElement('strong');
      v.textContent = r.value || '';
      row.append(l, v);
      el.appendChild(row);
    });
  }

  function positionChartTooltip(chart, tooltipModel, el) {
    if (!tooltipModel || tooltipModel.opacity === 0) {
      el.classList.remove('is-visible');
      return;
    }
    const parent = chart.canvas.parentNode;
    const { offsetLeft: left, offsetTop: top } = chart.canvas;
    el.classList.add('is-visible');
    let x = left + tooltipModel.caretX + 14;
    let y = top + tooltipModel.caretY - 12;
    const w = el.offsetWidth || 220;
    const h = el.offsetHeight || 80;
    if (x + w > parent.clientWidth - 8) x = left + tooltipModel.caretX - w - 14;
    if (y + h > parent.clientHeight - 8) y = parent.clientHeight - h - 8;
    if (y < 8) y = 8;
    el.style.left = `${x}px`;
    el.style.top = `${y}px`;
  }

  const crosshairPlugin = {
    id: 'pinkCrosshair',
    afterDraw(chart, _args, opts) {
      if (!opts || !opts.enabled) return;
      const active = chart.getActiveElements();
      if (!active || !active.length) return;
      const { ctx, chartArea } = chart;
      const x = active[0].element.x;
      const { accentRgb } = getChartColors();
      ctx.save();
      ctx.beginPath();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = rgba(accentRgb, 0.35);
      ctx.lineWidth = 1;
      ctx.moveTo(x, chartArea.top);
      ctx.lineTo(x, chartArea.bottom);
      ctx.stroke();
      ctx.restore();
    },
  };

  const horizontalTrackPlugin = {
    id: 'pinkHorizontalTrack',
    beforeDatasetsDraw(chart, _args, opts) {
      if (!opts || !opts.enabled) return;
      const meta = chart.getDatasetMeta(0);
      if (!meta || !meta.data) return;
      const { ctx, chartArea } = chart;
      ctx.save();
      ctx.fillStyle = opts.color || '#edf2f7';
      meta.data.forEach((bar) => {
        const h = bar.height;
        const y = bar.y - h / 2;
        const x = chartArea.left;
        const w = chartArea.right - chartArea.left;
        const radius = Math.min(7, h / 2);
        ctx.beginPath();
        ctx.roundRect(x, y, w, h, radius);
        ctx.fill();
      });
      ctx.restore();
    },
  };

  if (window.Chart && !window.Chart.registry.plugins.get('pinkCrosshair')) {
    window.Chart.register(crosshairPlugin, horizontalTrackPlugin);
  }

  function createChartCanvas(container, heightClass) {
    const wrap = document.createElement('div');
    wrap.className = `chart-canvas-wrap ${heightClass || ''}`.trim();
    const canvas = document.createElement('canvas');
    wrap.append(canvas);
    container.append(wrap);
    return canvas;
  }

  function renderChartEmpty(container, message) {
    const empty = document.createElement('p');
    empty.className = 'muted chart-empty';
    empty.textContent = message || 'Нет данных';
    container.append(empty);
  }

  function fmtChartPct(value) {
    const sign = value > 0 ? '+' : '';
    return `${sign}${fmtNum(value, 1)}%`;
  }

  function buildPriceDynamicsChart(canvas, data) {
    const labels = Array.isArray(data?.labels) ? data.labels : [];
    const cumulative = Array.isArray(data?.cumulative) ? data.cumulative : [];
    const newDdu = Array.isArray(data?.new_ddu) ? data.new_ddu : [];
    if (!labels.length || (!hasChartSeries(cumulative) && !hasChartSeries(newDdu))) return null;
    const { accent, accentRgb, secondary } = getChartColors();
    const ctx = canvas.getContext('2d');
    const gradient = ctx.createLinearGradient(0, 0, 0, canvas.parentNode.clientHeight || 320);
    gradient.addColorStop(0, rgba(accentRgb, 0.22));
    gradient.addColorStop(1, rgba(accentRgb, 0));

    const chart = new window.Chart(canvas, {
      type: 'line',
      data: {
        labels,
        datasets: [
          {
            label: 'Накопленная',
            data: cumulative,
            borderColor: accent,
            backgroundColor: gradient,
            fill: true,
            tension: 0.28,
            borderWidth: 2.5,
            pointRadius: 0,
            pointHoverRadius: 5,
            pointHoverBackgroundColor: accent,
            pointHoverBorderColor: '#fff',
            pointHoverBorderWidth: 2,
          },
          {
            label: 'Новые ДДУ',
            data: newDdu,
            borderColor: secondary,
            backgroundColor: 'transparent',
            fill: false,
            tension: 0.28,
            borderWidth: 2,
            borderDash: [6, 4],
            spanGaps: true,
            pointRadius: 0,
            pointHoverRadius: 5,
            pointHoverBackgroundColor: secondary,
            pointHoverBorderColor: '#fff',
            pointHoverBorderWidth: 2,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: { duration: 350 },
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            enabled: false,
            external: ({ chart: c, tooltip }) => {
              const el = getOrCreateChartTooltip(c);
              if (tooltip.opacity === 0) { el.classList.remove('is-visible'); return; }
              const i = tooltip.dataPoints?.[0]?.dataIndex ?? 0;
              const cum = cumulative[i];
              const neu = newDdu[i];
              const rows = [
                { label: 'Накопленная', value: cum != null ? `${fmtInt(cum)} ₽/м²` : '—', accent: true },
                { label: 'Новые ДДУ', value: neu != null ? `${fmtInt(neu)} ₽/м²` : '—' },
              ];
              if (cum != null && neu != null && Number(cum) !== 0) {
                rows.push({ label: 'Разница', value: fmtChartPct(((neu - cum) / cum) * 100), muted: true });
              }
              setChartTooltip(el, labels[i], rows);
              positionChartTooltip(c, tooltip, el);
            },
          },
          pinkCrosshair: { enabled: true },
        },
        scales: {
          x: { grid: { display: false }, ticks: { color: '#64748b', maxTicksLimit: 8, font: { size: 11 } } },
          y: { grid: { color: '#e8edf3' }, ticks: { color: '#64748b', callback: (v) => `${Math.round(Number(v) / 1000)}к` } },
        },
      },
    });
    const legend = document.createElement('div');
    legend.className = 'chart-custom-legend';
    const legendItems = [
      { label: 'Накопленная', color: accent, index: 0 },
      { label: 'Новые ДДУ', color: secondary, index: 1 },
    ];
    legendItems.forEach((item) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'chart-legend-item';
      btn.dataset.index = String(item.index);

      const dot = document.createElement('span');
      dot.className = 'chart-legend-dot';
      dot.style.setProperty('--dot-color', item.color);

      const text = document.createElement('span');
      text.className = 'chart-legend-text';
      text.textContent = item.label;

      btn.append(dot, text);
      btn.addEventListener('click', () => {
        const visible = chart.isDatasetVisible(item.index);
        chart.setDatasetVisibility(item.index, !visible);
        chart.update();
        btn.classList.toggle('is-off', visible);
      });
      legend.append(btn);
    });

    const wrap = canvas.parentNode;
    if (wrap && wrap.parentNode) {
      wrap.parentNode.insertBefore(legend, wrap);
    }

    chartInstances.push(chart);
    return chart;
  }

  function buildSalesVolumeChart(canvas, data) {
    const labels = Array.isArray(data?.labels) ? data.labels : [];
    const ddu = Array.isArray(data?.ddu) ? data.ddu : [];
    const areaM2 = Array.isArray(data?.area_m2) ? data.area_m2 : [];
    const revenueMln = Array.isArray(data?.revenue_mln) ? data.revenue_mln : [];
    if (!labels.length || !hasChartSeries(ddu)) return null;
    const { accent, accentRgb } = getChartColors();
    let activeIndex = null;

    const chart = new window.Chart(canvas, {
      type: 'bar',
      data: {
        labels,
        datasets: [{
          label: 'ДДУ / мес.',
          data: ddu,
          borderRadius: 8,
          borderSkipped: false,
          backgroundColor: (c) => {
            if (activeIndex == null) return rgba(accentRgb, 0.82);
            return c.dataIndex === activeIndex ? accent : rgba(accentRgb, 0.6);
          },
          hoverBackgroundColor: accent,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: { duration: 350 },
        onHover: (_evt, elements) => {
          const next = elements.length ? elements[0].index : null;
          if (next !== activeIndex) {
            activeIndex = next;
            chart.update('none');
          }
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            enabled: false,
            external: ({ chart: c, tooltip }) => {
              const el = getOrCreateChartTooltip(c);
              if (tooltip.opacity === 0) { el.classList.remove('is-visible'); return; }
              const i = tooltip.dataPoints?.[0]?.dataIndex ?? 0;
              setChartTooltip(el, labels[i], [
                { label: 'ДДУ', value: `${fmtNum(ddu[i] ?? 0, 1)} шт.`, accent: true },
                { label: 'Площадь', value: `${fmtInt(areaM2[i] ?? 0)} м²` },
                { label: 'Оборот', value: `${fmtNum(revenueMln[i] ?? 0, 2)} млн ₽` },
              ]);
              positionChartTooltip(c, tooltip, el);
            },
          },
          pinkCrosshair: { enabled: true },
        },
        scales: {
          x: { grid: { display: false }, ticks: { color: '#64748b', maxTicksLimit: 10, font: { size: 11 } } },
          y: { beginAtZero: true, grid: { color: '#e8edf3' }, ticks: { color: '#64748b' } },
        },
      },
    });
    canvas.addEventListener('mouseleave', () => {
      if (activeIndex != null) {
        activeIndex = null;
        chart.update('none');
      }
    });
    chartInstances.push(chart);
    return chart;
  }

  function buildRoomPricesChart(canvas, data) {
    const labels = Array.isArray(data?.labels) ? data.labels : [];
    const prices = Array.isArray(data?.prices) ? data.prices : [];
    const avgAreas = Array.isArray(data?.avg_areas) ? data.avg_areas : [];
    const minAreas = Array.isArray(data?.min_areas) ? data.min_areas : [];
    const maxAreas = Array.isArray(data?.max_areas) ? data.max_areas : [];
    if (!labels.length || !hasChartSeries(prices)) return null;
    const { accent, accentRgb } = getChartColors();
    let activeIndex = null;

    function formatAreaRange(minArea, maxArea) {
      if (minArea == null || maxArea == null) return null;
      const minText = fmtNum(minArea, 1);
      const maxText = fmtNum(maxArea, 1);
      return minText === maxText ? `${minText} м²` : `${minText}–${maxText} м²`;
    }

    const chart = new window.Chart(canvas, {
      type: 'bar',
      data: {
        labels,
        datasets: [{
          data: prices,
          borderRadius: 7,
          borderSkipped: false,
          barThickness: 34,
          backgroundColor: (c) => (activeIndex == null || c.dataIndex === activeIndex ? accent : rgba(accentRgb, 0.6)),
        }],
      },
      options: {
        indexAxis: 'y',
        responsive: true,
        maintainAspectRatio: false,
        animation: { duration: 350 },
        onHover: (_e, elements) => {
          const next = elements.length ? elements[0].index : null;
          if (next !== activeIndex) {
            activeIndex = next;
            chart.update('none');
          }
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            enabled: false,
            external: ({ chart: c, tooltip }) => {
              const el = getOrCreateChartTooltip(c);
              if (tooltip.opacity === 0) { el.classList.remove('is-visible'); return; }
              const i = tooltip.dataPoints?.[0]?.dataIndex ?? 0;
              const price = prices[i];
              const area = avgAreas[i];
              const rangeText = formatAreaRange(minAreas[i], maxAreas[i]);
              const rows = [{ label: 'Цена м²', value: `${fmtInt(price ?? 0)} ₽/м²`, accent: true }];
              if (rangeText) rows.push({ label: 'Диапазон', value: rangeText });
              if (area != null) rows.push({ label: 'Ср. площадь', value: `${fmtNum(area, 1)} м²` });
              if (area != null && price != null) rows.push({ label: 'Стоимость кв.', value: `≈ ${fmtInt(price * area)} ₽`, muted: true });
              setChartTooltip(el, labels[i], rows);
              positionChartTooltip(c, tooltip, el);
            },
          },
          pinkHorizontalTrack: { enabled: true, color: '#edf2f7' },
        },
        scales: {
          x: { beginAtZero: true, grid: { color: '#e8edf3' }, ticks: { color: '#64748b', callback: (v) => `${Math.round(Number(v) / 1000)}к` } },
          y: {
            grid: { display: false },
            ticks: {
              color: '#334155',
              font: { size: 12, weight: '500' },
              callback: (_value, index) => {
                const label = labels[index] ?? '';
                const rangeText = formatAreaRange(minAreas[index], maxAreas[index]);
                return rangeText ? [label, rangeText] : label;
              },
            },
          },
        },
      },
    });
    canvas.addEventListener('mouseleave', () => {
      if (activeIndex != null) {
        activeIndex = null;
        chart.update('none');
      }
    });
    chartInstances.push(chart);
    return chart;
  }

  function buildLotStructureChart(canvas, data, mode) {
    const labels = Array.isArray(data?.labels) ? data.labels : [];
    const counts = Array.isArray(data?.counts) ? data.counts : [];
    const areas = Array.isArray(data?.areas) ? data.areas : [];
    const values = mode === 'area' ? areas : counts;
    if (!labels.length || !hasChartSeries(values)) return null;
    const { accent, accentRgb } = getChartColors();
    let activeIndex = null;
    const totalCount = counts.reduce((a, b) => a + (Number(b) || 0), 0) || 1;
    const totalArea = areas.reduce((a, b) => a + (Number(b) || 0), 0) || 1;

    const chart = new window.Chart(canvas, {
      type: 'bar',
      data: {
        labels,
        datasets: [{
          data: values,
          borderRadius: 7,
          borderSkipped: false,
          barThickness: 34,
          backgroundColor: (c) => (activeIndex == null || c.dataIndex === activeIndex ? accent : rgba(accentRgb, 0.6)),
        }],
      },
      options: {
        indexAxis: 'y',
        responsive: true,
        maintainAspectRatio: false,
        animation: { duration: 350 },
        onHover: (_e, elements) => {
          const next = elements.length ? elements[0].index : null;
          if (next !== activeIndex) {
            activeIndex = next;
            chart.update('none');
          }
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            enabled: false,
            external: ({ chart: c, tooltip }) => {
              const el = getOrCreateChartTooltip(c);
              if (tooltip.opacity === 0) { el.classList.remove('is-visible'); return; }
              const i = tooltip.dataPoints?.[0]?.dataIndex ?? 0;
              const count = Number(counts[i] || 0);
              const area = Number(areas[i] || 0);
              setChartTooltip(el, labels[i], [
                { label: 'Квартир', value: `${fmtInt(count)} шт. (${fmtNum((count / totalCount) * 100, 1)}%)`, accent: mode === 'count' },
                { label: 'Площадь', value: `${fmtInt(area)} м² (${fmtNum((area / totalArea) * 100, 1)}%)`, accent: mode === 'area' },
              ]);
              positionChartTooltip(c, tooltip, el);
            },
          },
          pinkHorizontalTrack: { enabled: true, color: '#edf2f7' },
        },
        scales: {
          x: {
            beginAtZero: true,
            grid: { color: '#e8edf3' },
            ticks: {
              color: '#64748b',
              callback: (v) => (mode === 'area' ? `${fmtInt(v)} м²` : fmtInt(v)),
            },
          },
          y: { grid: { display: false }, ticks: { color: '#334155', font: { size: 12, weight: '500' } } },
        },
      },
    });
    canvas.addEventListener('mouseleave', () => {
      if (activeIndex != null) {
        activeIndex = null;
        chart.update('none');
      }
    });
    chartInstances.push(chart);
    return chart;
  }

  function fmtInt(value) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    return Math.round(Number(value)).toLocaleString('ru-RU');
  }

  function fmtNum(value, digits = 1) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    return Number(value).toLocaleString('ru-RU', {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  function fmtRadius(meters) {
    if (!Number.isFinite(Number(meters))) return '—';
    const value = Number(meters);
    if (value >= 1000) {
      return `${(value / 1000).toLocaleString('ru-RU')} км`;
    }
    return `${Math.round(value)} м`;
  }

  function fmtDistance(meters) {
    if (!Number.isFinite(meters)) return '—';
    if (meters < 1000) return `${Math.round(meters)} м`;
    return `${(meters / 1000).toFixed(1).replace('.', ',')} км`;
  }

  function fmtPriceMln(rubles) {
    if (rubles == null || !Number.isFinite(Number(rubles))) return '—';
    return `${fmtNum(Number(rubles) / 1_000_000, 2)} млн ₽`;
  }

  // =========================================================================
  // Единый плавающий поповер с формулами (hover + клик для закрепления + Esc)
  // =========================================================================
  const FormulaPopover = (() => {
    const specs = new WeakMap();
    let popEl = null;
    let popTitle = null;
    let popBadge = null;
    let popDesc = null;
    let popBox = null;
    let popMeta = null;

    let activeTrigger = null;
    let pinnedTrigger = null;
    let pinnedKey = null;
    let pinnedScope = null;
    let showTimer = null;
    let hideTimer = null;
    let initialized = false;

    function ensureDom() {
      if (popEl) return;
      popEl = document.createElement('aside');
      popEl.id = 'formula-popover';
      popEl.className = 'formula-popover';
      popEl.hidden = true;
      popEl.setAttribute('role', 'tooltip');

      popEl.innerHTML =
        '<div class="formula-pop-head">' +
          '<span class="formula-pop-title"></span>' +
          '<span class="formula-pop-badge"></span>' +
        '</div>' +
        '<p class="formula-pop-desc"></p>' +
        '<div class="formula-pop-box"></div>' +
        '<p class="formula-pop-meta" hidden></p>';

      popTitle = popEl.querySelector('.formula-pop-title');
      popBadge = popEl.querySelector('.formula-pop-badge');
      popDesc = popEl.querySelector('.formula-pop-desc');
      popBox = popEl.querySelector('.formula-pop-box');
      popMeta = popEl.querySelector('.formula-pop-meta');

      popEl.addEventListener('pointerenter', () => {
        window.clearTimeout(hideTimer);
      });
      popEl.addEventListener('pointerleave', (e) => {
        if (e.pointerType === 'touch' || pinnedTrigger) return;
        scheduleHide();
      });

      document.body.appendChild(popEl);
    }

    function position(trigger) {
      if (!popEl || !trigger || !document.body.contains(trigger)) return;
      const rect = trigger.getBoundingClientRect();
      if (rect.width === 0 && rect.height === 0) return;

      const popW = popEl.offsetWidth || 320;
      const popH = popEl.offsetHeight || 130;
      const margin = 12;
      const gap = 8;

      let left = rect.left + rect.width / 2 - popW / 2;
      left = Math.max(margin, Math.min(window.innerWidth - popW - margin, left));

      let top = rect.bottom + gap;
      if (top + popH > window.innerHeight - margin) {
        const aboveTop = rect.top - gap - popH;
        if (aboveTop >= margin) {
          top = aboveTop;
        } else {
          top = Math.max(margin, window.innerHeight - popH - margin);
        }
      }

      popEl.style.left = `${Math.round(left)}px`;
      popEl.style.top = `${Math.round(top)}px`;
    }

    function renderContent(trigger, pinned) {
      const entry = specs.get(trigger);
      if (!entry) return false;
      const spec = typeof entry.getSpec === 'function' ? entry.getSpec() : entry.getSpec;
      if (!spec) return false;

      ensureDom();
      popTitle.textContent = spec.title || 'Расчёт показателя';
      popBadge.textContent = pinned ? 'Закреплено · Esc' : 'Клик — закрепить';
      popDesc.textContent = spec.desc || '';

      if (spec.formula) {
        popBox.textContent = spec.formula;
        popBox.hidden = false;
      } else {
        popBox.textContent = '';
        popBox.hidden = true;
      }

      if (spec.meta) {
        popMeta.textContent = spec.meta;
        popMeta.hidden = false;
      } else {
        popMeta.textContent = '';
        popMeta.hidden = true;
      }

      popEl.classList.toggle('is-pinned', pinned);
      return true;
    }

    function open(trigger, pinned = false) {
      if (!trigger || !document.body.contains(trigger)) return;
      if (!renderContent(trigger, pinned)) return;

      if (activeTrigger && activeTrigger !== trigger) {
        activeTrigger.classList.remove('is-formula-active');
      }
      if (pinnedTrigger && pinnedTrigger !== trigger) {
        pinnedTrigger.classList.remove('is-formula-pinned');
        pinnedTrigger.setAttribute('aria-expanded', 'false');
      }

      activeTrigger = trigger;
      trigger.classList.add('is-formula-active');

      if (pinned) {
        const entry = specs.get(trigger);
        pinnedTrigger = trigger;
        pinnedKey = entry?.key || null;
        pinnedScope = entry?.scope || null;
        trigger.classList.add('is-formula-pinned');
        trigger.setAttribute('aria-expanded', 'true');
      } else {
        trigger.setAttribute('aria-expanded', 'false');
      }

      popEl.hidden = false;
      popEl.style.visibility = 'hidden';
      position(trigger);
      popEl.style.visibility = '';
      window.requestAnimationFrame(() => {
        if (popEl && !popEl.hidden) popEl.classList.add('is-visible');
      });
    }

    function close(force = false) {
      window.clearTimeout(showTimer);
      window.clearTimeout(hideTimer);
      if (!force && pinnedTrigger) return;

      if (pinnedTrigger) {
        pinnedTrigger.classList.remove('is-formula-pinned', 'is-formula-active');
        pinnedTrigger.setAttribute('aria-expanded', 'false');
        pinnedTrigger = null;
        pinnedKey = null;
        pinnedScope = null;
      }
      if (activeTrigger) {
        activeTrigger.classList.remove('is-formula-active');
        activeTrigger = null;
      }
      if (popEl) {
        popEl.classList.remove('is-visible', 'is-pinned');
        popEl.hidden = true;
      }
    }

    function scheduleHide() {
      window.clearTimeout(hideTimer);
      hideTimer = window.setTimeout(() => close(false), 120);
    }

    function isTriggerVisibleInContainer(trigger) {
      const container = trigger.closest('.object-stats-body, .object-list');
      if (!container) return true;
      const tRect = trigger.getBoundingClientRect();
      const cRect = container.getBoundingClientRect();
      return tRect.bottom > cRect.top + 4 && tRect.top < cRect.bottom - 4;
    }

    function initGlobalListeners() {
      if (initialized) return;
      initialized = true;

      document.addEventListener('pointerover', (e) => {
        if (e.pointerType === 'touch' || pinnedTrigger) return;
        const trigger = e.target.closest?.('[data-formula-trigger]');
        if (!trigger) return;
        window.clearTimeout(hideTimer);
        if (activeTrigger === trigger && popEl && !popEl.hidden) return;
        window.clearTimeout(showTimer);
        showTimer = window.setTimeout(() => open(trigger, false), 135);
      });

      document.addEventListener('pointerout', (e) => {
        if (e.pointerType === 'touch' || pinnedTrigger) return;
        const trigger = e.target.closest?.('[data-formula-trigger]');
        if (!trigger) return;
        const next = e.relatedTarget;
        if (next && (trigger.contains(next) || popEl?.contains(next))) return;
        window.clearTimeout(showTimer);
        scheduleHide();
      });

      document.addEventListener('click', (e) => {
        if (popEl && popEl.contains(e.target)) return;
        const trigger = e.target.closest?.('[data-formula-trigger]');
        if (trigger) {
          e.stopPropagation();
          window.clearTimeout(showTimer);
          window.clearTimeout(hideTimer);
          if (pinnedTrigger === trigger) {
            close(true);
          } else {
            open(trigger, true);
          }
          return;
        }
        if (pinnedTrigger) {
          close(true);
        }
      });

      document.addEventListener(
        'keydown',
        (e) => {
          if (e.key === 'Escape' && (pinnedTrigger || (popEl && !popEl.hidden))) {
            e.preventDefault();
            e.stopImmediatePropagation();
            close(true);
            return;
          }
          if ((e.key === 'Enter' || e.key === ' ') && document.activeElement) {
            const trigger = document.activeElement.closest?.('[data-formula-trigger]');
            if (trigger) {
              e.preventDefault();
              e.stopPropagation();
              if (pinnedTrigger === trigger) {
                close(true);
              } else {
                open(trigger, true);
              }
            }
          }
        },
        true
      );

      window.addEventListener(
        'scroll',
        () => {
          if (!popEl || popEl.hidden || !activeTrigger) return;
          if (!document.body.contains(activeTrigger)) {
            close(true);
            return;
          }
          if (!pinnedTrigger) {
            close(false);
            return;
          }
          if (!isTriggerVisibleInContainer(pinnedTrigger)) {
            close(true);
            return;
          }
          position(pinnedTrigger);
        },
        true
      );

      window.addEventListener('resize', () => {
        if (!popEl || popEl.hidden || !activeTrigger) return;
        if (!document.body.contains(activeTrigger)) {
          close(true);
          return;
        }
        position(activeTrigger);
      });
    }

    function attach(el, getSpec, options = {}) {
      if (!el) return el;
      initGlobalListeners();
      el.dataset.formulaTrigger = '1';
      if (options.key) el.dataset.formulaKey = options.key;
      if (options.scope) el.dataset.formulaScope = options.scope;
      el.classList.add('has-formula-trigger');

      if (!el.hasAttribute('tabindex')) el.tabIndex = 0;
      if (!el.hasAttribute('role')) el.setAttribute('role', 'button');
      el.setAttribute('aria-expanded', 'false');

      if (options.pill !== false && !el.querySelector('.formula-info-pill')) {
        const pill = document.createElement('span');
        pill.className = 'formula-info-pill';
        pill.setAttribute('aria-hidden', 'true');
        pill.textContent = 'i';
        const labelTarget = el.querySelector('.area-kpi-label, .object-metric-head');
        if (labelTarget) {
          labelTarget.append(pill);
        } else {
          el.append(pill);
        }
      }

      specs.set(el, {
        getSpec,
        key: options.key || null,
        scope: options.scope || null,
      });
      return el;
    }

    function syncScope(scope, rootEl) {
      if (!pinnedScope || pinnedScope !== scope) return;
      if (!pinnedKey || !rootEl) {
        close(true);
        return;
      }
      const nextTrigger = rootEl.querySelector(
        `[data-formula-scope="${CSS.escape(scope)}"][data-formula-key="${CSS.escape(pinnedKey)}"]`
      );
      if (nextTrigger) {
        open(nextTrigger, true);
      } else {
        close(true);
      }
    }

    return Object.freeze({ attach, close, syncScope });
  })();

  window.FormulaPopover = FormulaPopover;

  function ensureOverlay() {
    if (overlay) return;

    overlay = document.createElement('div');
    overlay.className = 'object-stats-overlay';
    overlay.hidden = true;
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-labelledby', 'object-stats-title');

    const panel = document.createElement('div');
    panel.className = 'object-stats-panel';

    const header = document.createElement('div');
    header.className = 'object-stats-header';

    backBtn = document.createElement('button');
    backBtn.type = 'button';
    backBtn.className = 'object-stats-back';
    backBtn.textContent = '← Радиус';
    backBtn.title = 'Вернуться к сводке по радиусу';
    backBtn.hidden = true;
    backBtn.addEventListener('click', () => {
      if (currentPoint) loadArea(currentPoint.lat, currentPoint.lng, currentRadius);
    });

    titleEl = document.createElement('h2');
    titleEl.id = 'object-stats-title';
    titleEl.className = 'object-stats-title';
    titleEl.textContent = 'Статистика';

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'object-stats-close';
    closeBtn.setAttribute('aria-label', 'Закрыть статистику');
    closeBtn.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="2" stroke-linecap="round" aria-hidden="true">' +
      '<path d="M6 6l12 12M18 6L6 18"/></svg>';
    closeBtn.addEventListener('click', hide);

    header.append(backBtn, titleEl, closeBtn);

    bodyEl = document.createElement('div');
    bodyEl.className = 'object-stats-body';

    loadingEl = document.createElement('p');
    loadingEl.className = 'object-stats-loading';
    loadingEl.textContent = 'Загружаем статистику…';

    errorEl = document.createElement('p');
    errorEl.className = 'object-stats-error';
    errorEl.hidden = true;

    bodyEl.append(loadingEl, errorEl);
    panel.append(header, bodyEl);
    overlay.append(panel);

    const host = document.querySelector('.map-section') || document.body;
    host.appendChild(overlay);

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !overlay.hidden) hide();
    });
  }

  function clearDynamicContent() {
    destroyAllCharts();
    bodyEl.querySelectorAll('.object-stats-content').forEach((el) => el.remove());
  }

  function hide() {
    if (!overlay) return;
    FormulaPopover.close(true);
    destroyAllCharts();
    overlay.hidden = true;
    overlay.classList.remove('is-area-mode');
    currentMode = null;
    window.clearTimeout(areaReloadTimer);
    currentController?.abort();
    currentController = null;
    updateAreaButton();
  }

  function showLoading(title, mode) {
    ensureOverlay();
    if (currentMode !== mode) {
      FormulaPopover.close(true);
    }
    currentMode = mode;
    overlay.hidden = false;
    overlay.classList.toggle('is-area-mode', mode === 'area');
    backBtn.hidden = !(mode === 'object' && currentPoint);
    titleEl.textContent = title || 'Статистика';
    loadingEl.hidden = false;
    loadingEl.textContent =
      mode === 'area' ? 'Считаем сводку по локации…' : 'Загружаем статистику…';
    errorEl.hidden = true;
    clearDynamicContent();
    updateAreaButton();
  }

  function showError(message) {
    FormulaPopover.close(true);
    loadingEl.hidden = true;
    errorEl.hidden = false;
    errorEl.textContent = message;
  }

  function makeKpiCard(label, value, sub = '', options = {}) {
    const { accent = false, key = null, scope = 'area', formulaSpec = null } = options;
    const card = document.createElement('div');
    card.className = accent ? 'area-kpi-card is-accent' : 'area-kpi-card';

    const labelEl = document.createElement('span');
    labelEl.className = 'area-kpi-label';
    const labelText = document.createElement('span');
    labelText.className = 'area-kpi-label-text';
    labelText.textContent = label;
    labelEl.append(labelText);

    const valEl = document.createElement('strong');
    valEl.className = 'area-kpi-value';
    valEl.textContent = value;

    card.append(labelEl, valEl);

    if (sub) {
      const subEl = document.createElement('span');
      subEl.className = 'area-kpi-sub';
      subEl.textContent = sub;
      card.append(subEl);
    }

    if (formulaSpec) {
      FormulaPopover.attach(card, formulaSpec, { key, scope });
    }
    return card;
  }

  function renderObjectCharts(data) {
    if (data.object?.name) titleEl.textContent = data.object.name;
    loadingEl.hidden = true;
    errorEl.hidden = true;
    lastRenderedObjectData = data;
    lastRenderedAreaData = null;

    const wrap = document.createElement('div');
    wrap.className = 'object-stats-content';

    const s = data.summary || {};
    if (s.accumulated_m2 != null || s.new_m2 != null || s.sales_pace != null) {
      const strip = document.createElement('div');
      strip.className = 'area-kpi-grid object-kpi-strip';

      strip.append(
        makeKpiCard(
          'Цена м² (новые ДДУ)',
          s.new_m2 ? `${fmtInt(s.new_m2)} ₽` : '—',
          s.delta_period || 'нет свежей дельты',
          {
            key: 'obj_new_m2',
            scope: 'object',
            formulaSpec: () =>
              s.new_m2 && s.delta_price && s.delta_area
                ? {
                    title: 'Цена м² (новые ДДУ)',
                    desc: 'Прирост суммарной цены жилых ДДУ между двумя последними отчётами ПД, делённый на прирост проданной площади.',
                    formula: `${fmtPriceMln(s.delta_price)} ÷ ${fmtNum(s.delta_area, 1)} м² = ${fmtInt(s.new_m2)} ₽/м²`,
                    meta: `Период отчётов: ${s.delta_period} · ${fmtInt(s.delta_count)} ДДУ`,
                  }
                : {
                    title: 'Цена м² (новые ДДУ)',
                    desc: 'Считается по разнице (дельте) между двумя последовательными декларациями.',
                    formula:
                      s.reports_count <= 1
                        ? 'В базе только 1 отчёт с продажами — дельту вычислить нельзя'
                        : 'Нет прироста жилых ДДУ в последних отчётах ПД',
                  },
          }
        )
      );

      strip.append(
        makeKpiCard(
          'Темп продаж',
          s.sales_pace != null ? `${fmtNum(s.sales_pace, 1)} ДДУ/мес.` : '—',
          s.delta_period
            ? `+${fmtInt(s.delta_count)} ДДУ за ${s.delta_months} мес.`
            : 'нет свежей дельты',
          {
            key: 'obj_sales_pace',
            scope: 'object',
            formulaSpec: () =>
              s.sales_pace != null && s.delta_count != null
                ? {
                    title: 'Темп продаж ЖК',
                    desc: 'Прирост количества заключённых ДДУ между двумя последними декларациями, делённый на число месяцев между ними.',
                    formula: `${fmtInt(s.delta_count)} ДДУ ÷ ${s.delta_months} мес. = ${fmtNum(s.sales_pace, 1)} ДДУ/мес.`,
                    meta: `Период отчётов: ${s.delta_period}`,
                  }
                : {
                    title: 'Темп продаж ЖК',
                    desc: 'Требует минимум два отчёта ПД с приростом договоров ДДУ.',
                    formula:
                      s.reports_count <= 1
                        ? 'В базе только 1 отчёт с продажами — прирост за месяц не определить'
                        : 'Новых жилых ДДУ в последнем периоде не зафиксировано',
                  },
          }
        )
      );

      strip.append(
        makeKpiCard(
          'Накопленная цена м²',
          s.accumulated_m2 ? `${fmtInt(s.accumulated_m2)} ₽` : '—',
          s.latest_period
            ? `по ${s.latest_period} · ${fmtInt(s.accumulated_ddu)} ДДУ`
            : '',
          {
            key: 'obj_acc_m2',
            scope: 'object',
            formulaSpec: () =>
              s.accumulated_m2 && s.accumulated_price && s.accumulated_area
                ? {
                    title: 'Накопленная средняя цена м²',
                    desc: 'Общая сумма всех жилых ДДУ с начала продаж по последнему отчёту ПД, делённая на всю проданную площадь.',
                    formula: `${fmtPriceMln(s.accumulated_price)} ÷ ${fmtNum(s.accumulated_area, 1)} м² = ${fmtInt(s.accumulated_m2)} ₽/м²`,
                    meta: `Всего в отчёте на ${s.latest_period}: ${fmtInt(s.accumulated_ddu)} ДДУ`,
                  }
                : {
                    title: 'Накопленная средняя цена м²',
                    desc: 'Нет валидных данных в разделе 19.7 проектной декларации.',
                  },
          }
        )
      );

      wrap.append(strip);
    }

    const chartData = data.chart_data || {};

    const price = document.createElement('section');
    price.className = 'object-stats-chart';
    const priceHead = document.createElement('div');
    priceHead.className = 'chart-heading';
    priceHead.setAttribute('role', 'heading');
    priceHead.setAttribute('aria-level', '3');
    priceHead.textContent = 'Цена м² по месяцам';
    price.append(priceHead);
    if (window.Chart && chartData.price_dynamics) {
      const canvas = createChartCanvas(price, 'chart-canvas-line');
      const chart = buildPriceDynamicsChart(canvas, chartData.price_dynamics);
      if (!chart) { canvas.parentNode.remove(); renderChartEmpty(price, 'Нет данных о продажах'); }
    } else if (data.price_svg) {
      const legacy = document.createElement('div');
      legacy.innerHTML = data.price_svg;
      price.append(...legacy.childNodes);
    } else {
      renderChartEmpty(price, 'Нет данных о продажах');
    }

    const rooms = document.createElement('section');
    rooms.className = 'object-stats-chart';
    const roomsHead = document.createElement('div');
    roomsHead.className = 'chart-heading';
    roomsHead.setAttribute('role', 'heading');
    roomsHead.setAttribute('aria-level', '3');
    roomsHead.textContent = 'Цена м² по типу квартиры';
    rooms.append(roomsHead);
    if (window.Chart && chartData.room_prices) {
      const canvas = createChartCanvas(rooms, 'chart-canvas-hbar');
      const chart = buildRoomPricesChart(canvas, chartData.room_prices);
      if (!chart) { canvas.parentNode.remove(); renderChartEmpty(rooms, 'Нет данных для расчёта'); }
    } else if (data.rooms_svg) {
      const legacy = document.createElement('div');
      legacy.innerHTML = data.rooms_svg;
      rooms.append(...legacy.childNodes);
    } else {
      renderChartEmpty(rooms, 'Нет данных для расчёта');
    }

    wrap.append(price, rooms);
    bodyEl.append(wrap);
    FormulaPopover.syncScope('object', wrap);
  }

  function renderObjectsTable(rows) {
    const section = document.createElement('section');
    section.className = 'object-stats-chart';

    const heading = document.createElement('div');
    heading.className = 'chart-heading';
    heading.setAttribute('role', 'heading');
    heading.setAttribute('aria-level', '3');
    heading.textContent = `Сравнение ЖК в радиусе (${rows.length})`;
    section.append(heading);

    if (!rows.length) {
      const empty = document.createElement('p');
      empty.className = 'muted';
      empty.textContent = 'Объекты не найдены';
      section.append(empty);
      return section;
    }

    const sortState = { key: 'distance_m', dir: 1 };

    const tableWrap = document.createElement('div');
    tableWrap.className = 'area-table-wrap';

    const table = document.createElement('table');
    table.className = 'area-objects-table';

    const thead = document.createElement('thead');
    const headRow = document.createElement('tr');
    const columns = [
      { key: 'name', label: 'Объект', numeric: false },
      { key: 'distance_m', label: 'Дист.', numeric: true },
      { key: 'price_m2', label: '₽/м²', numeric: true },
      { key: 'sales_pace', label: 'ДДУ/м', numeric: true },
      { key: 'sell_through_pct', label: 'Прод.', numeric: true },
    ];

    const tbody = document.createElement('tbody');

    function drawRows() {
      const sorted = [...rows].sort((a, b) => {
        const av = a[sortState.key];
        const bv = b[sortState.key];
        if (av == null && bv == null) return 0;
        if (av == null) return 1;
        if (bv == null) return -1;
        if (typeof av === 'string') return av.localeCompare(bv, 'ru') * sortState.dir;
        return (av - bv) * sortState.dir;
      });

      tbody.replaceChildren();
      sorted.forEach((obj) => {
        const tr = document.createElement('tr');
        tr.className = 'area-object-row';
        tr.title = 'Открыть детальную статистику объекта';

        const tdName = document.createElement('td');
        tdName.className = 'col-name';
        const nameSpan = document.createElement('strong');
        nameSpan.textContent = obj.name;
        const metaSpan = document.createElement('span');
        metaSpan.className = 'row-sub';
        const metaParts = [];
        if (obj.site_status) metaParts.push(obj.site_status);
        if (obj.ready_date) metaParts.push(obj.ready_date.slice(0, 4));
        if (obj.total_lots) metaParts.push(`${obj.total_lots} кв.`);
        metaSpan.textContent = metaParts.join(' · ');
        tdName.append(nameSpan, metaSpan);

        const tdDist = document.createElement('td');
        tdDist.className = 'col-num';
        tdDist.textContent = fmtDistance(obj.distance_m);

        const tdPrice = document.createElement('td');
        tdPrice.className = 'col-num';
        tdPrice.textContent = obj.price_m2
          ? `${Math.round(obj.price_m2 / 1000)}к`
          : (obj.accumulated_m2 ? `${Math.round(obj.accumulated_m2 / 1000)}к*` : '—');
        if (!obj.price_m2 && obj.accumulated_m2) {
          tdPrice.title = `Накопленная средняя: ${fmtInt(obj.accumulated_m2)} ₽/м²`;
        } else if (obj.price_m2) {
          tdPrice.title = `По новым ДДУ: ${fmtInt(obj.price_m2)} ₽/м²`;
        }

        const tdPace = document.createElement('td');
        tdPace.className = 'col-num';
        tdPace.textContent = obj.sales_pace != null ? fmtNum(obj.sales_pace, 1) : '—';

        const tdSell = document.createElement('td');
        tdSell.className = 'col-num';
        tdSell.textContent = obj.sell_through_pct != null ? `${Math.round(obj.sell_through_pct)}%` : '—';

        tr.append(tdName, tdDist, tdPrice, tdPace, tdSell);
        tr.addEventListener('click', () => {
          window.kazanMap?.openObject(obj.id);
          loadObject(obj.id, obj.name);
        });
        tbody.append(tr);
      });
    }

    function updateSortHeaders() {
      headRow.querySelectorAll('th').forEach((el) => {
        const isCurrent = el.dataset.key === sortState.key;
        el.classList.toggle('is-sorted', isCurrent);
        el.textContent = isCurrent
          ? `${el.dataset.label} ${sortState.dir === 1 ? '↑' : '↓'}`
          : el.dataset.label;
      });
    }

    columns.forEach((col) => {
      const th = document.createElement('th');
      th.className = col.numeric ? 'col-num is-sortable' : 'is-sortable';
      th.dataset.key = col.key;
      th.dataset.label = col.label;
      th.addEventListener('click', () => {
        if (sortState.key === col.key) {
          sortState.dir *= -1;
        } else {
          sortState.key = col.key;
          sortState.dir = col.key === 'distance_m' || col.key === 'name' ? 1 : -1;
        }
        updateSortHeaders();
        drawRows();
      });
      headRow.append(th);
    });
    updateSortHeaders();

    thead.append(headRow);
    table.append(thead, tbody);
    tableWrap.append(table);
    section.append(tableWrap);

    const hint = document.createElement('p');
    hint.className = 'area-table-hint';
    hint.textContent = '* указана накопленная средняя (нет свежих дельт). Клик по строке открывает графики ЖК.';
    section.append(hint);

    drawRows();
    return section;
  }

  function renderAreaStats(data) {
    loadingEl.hidden = true;
    errorEl.hidden = true;
    lastRenderedAreaData = data;
    lastRenderedObjectData = null;

    const rLabel = fmtRadius(data.area?.radius ?? currentRadius);
    titleEl.textContent = `Аналитика в радиусе ${rLabel}`;

    const wrap = document.createElement('div');
    wrap.className = 'object-stats-content';

    const kpis = data.kpis || {};
    const fm = data.formula_meta || {};

    if (!kpis.objects_total) {
      FormulaPopover.close(true);
      const empty = document.createElement('p');
      empty.className = 'muted';
      empty.textContent = 'В выбранном радиусе нет объектов. Попробуйте увеличить радиус или сместить точку.';
      wrap.append(empty);
      bodyEl.append(wrap);
      return;
    }

    // 1. Сетка KPI с живыми формулами
    const kpiGrid = document.createElement('div');
    kpiGrid.className = 'area-kpi-grid';

    const priceSubParts = [];
    if (kpis.median_object_m2) priceSubParts.push(`медиана ${fmtInt(kpis.median_object_m2)} ₽`);
    if (kpis.yoy_change_pct != null) {
      const sign = kpis.yoy_change_pct > 0 ? '+' : '';
      priceSubParts.push(`${sign}${fmtNum(kpis.yoy_change_pct, 1)}% г/г`);
    }
    kpiGrid.append(
      makeKpiCard(
        'Цена м² (новые ДДУ)',
        kpis.avg_new_m2 ? `${fmtInt(kpis.avg_new_m2)} ₽` : '—',
        priceSubParts.join(' · '),
        {
          key: 'price_new',
          scope: 'area',
          formulaSpec: () => {
            if (!kpis.avg_new_m2 || !fm.demand_total_price || !fm.demand_total_area) {
              return {
                title: 'Цена м² (новые ДДУ)',
                desc: 'Средневзвешенная цена м² новых жилых договоров в радиусе.',
                formula: 'Нет свежих приростов ДДУ между отчётами ПД',
              };
            }
            const metaParts = [];
            if (fm.demand_period_label) metaParts.push(`Окно: ${fm.demand_period_label}`);
            if (fm.recent_price_objects) metaParts.push(`медиана по ${fm.recent_price_objects} ЖК`);
            if (fm.yoy_recent_m2 && fm.yoy_prev_m2) {
              metaParts.push(`г/г: ${fmtInt(fm.yoy_recent_m2)} vs ${fmtInt(fm.yoy_prev_m2)} ₽/м²`);
            }
            return {
              title: 'Цена м² (новые ДДУ)',
              desc: `Сумма цен новых жилых сделок в локации за ${fm.demand_window_months || 'последние'} мес., делённая на их общую площадь.`,
              formula: `${fmtPriceMln(fm.demand_total_price)} ÷ ${fmtNum(fm.demand_total_area, 1)} м² = ${fmtInt(kpis.avg_new_m2)} ₽/м²`,
              meta: metaParts.join(' · '),
            };
          },
        }
      )
    );

    let rangeVal = '—';
    if (kpis.min_object_m2 && kpis.max_object_m2) {
      const minK = Math.round(kpis.min_object_m2 / 1000);
      const maxK = Math.round(kpis.max_object_m2 / 1000);
      rangeVal = minK === maxK ? `${minK}к ₽` : `${minK}–${maxK}к ₽`;
    }
    kpiGrid.append(
      makeKpiCard(
        'Разброс по ЖК / накопл.',
        rangeVal,
        kpis.accumulated_m2 ? `накопл. ср. ${fmtInt(kpis.accumulated_m2)} ₽/м²` : '',
        {
          key: 'price_range',
          scope: 'area',
          formulaSpec: () => ({
            title: 'Разброс по ЖК и накопленная цена',
            desc: 'Сверху — минимум и максимум цены м² среди ЖК со сделками за 12 мес. Снизу — накопленная цена по всем ДДУ за всё время стройки.',
            formula:
              kpis.accumulated_m2 && fm.acc_total_price && fm.acc_total_area
                ? `Накопл.: ${fmtPriceMln(fm.acc_total_price)} ÷ ${fmtNum(fm.acc_total_area, 1)} м² = ${fmtInt(kpis.accumulated_m2)} ₽/м²`
                : 'Недостаточно данных по продажам в радиусе',
            meta: `Активных ЖК в вилке: ${fm.recent_price_objects || 0} · Всего с ДДУ: ${kpis.objects_with_sales || 0}`,
          }),
        }
      )
    );

    const demandSubParts = [];
    if (kpis.monthly_area) demandSubParts.push(`${fmtInt(kpis.monthly_area)} м²/мес.`);
    if (kpis.monthly_revenue_mln) demandSubParts.push(`~${fmtNum(kpis.monthly_revenue_mln, 1)} млн ₽/мес.`);
    kpiGrid.append(
      makeKpiCard(
        'Спрос в локации',
        kpis.monthly_ddu != null ? `${fmtNum(kpis.monthly_ddu, 1)} ДДУ/мес.` : '—',
        demandSubParts.join(' · '),
        {
          key: 'demand',
          scope: 'area',
          formulaSpec: () =>
            kpis.monthly_ddu != null && fm.demand_total_ddu && fm.demand_window_months
              ? {
                  title: 'Темп спроса в локации',
                  desc: 'Прирост заключённых жилых ДДУ за последние 6 мес., делённый на число месяцев в окне (пропуски ПД до 3 мес. делятся поровну).',
                  formula: `${fmtNum(fm.demand_total_ddu, 1)} ДДУ ÷ ${fm.demand_window_months} мес. = ${fmtNum(kpis.monthly_ddu, 1)} ДДУ/мес.`,
                  meta: `Период ${fm.demand_period_label}: ${fmtNum(fm.demand_total_area, 1)} м² на ${fmtPriceMln(fm.demand_total_price)}`,
                }
              : {
                  title: 'Темп спроса в локации',
                  desc: 'Считается по приросту ДДУ между последовательными декларациями объектов в радиусе.',
                  formula: 'Нет свежих приростов ДДУ в выбранном радиусе',
                },
        }
      )
    );

    kpiGrid.append(
      makeKpiCard(
        'Средний чек сделки',
        kpis.avg_deal_price ? fmtPriceMln(kpis.avg_deal_price) : '—',
        kpis.avg_deal_area ? `ср. лот ${fmtNum(kpis.avg_deal_area, 1)} м²` : '',
        {
          key: 'avg_check',
          scope: 'area',
          formulaSpec: () =>
            kpis.avg_deal_price && fm.demand_total_price && fm.demand_total_ddu
              ? {
                  title: 'Средний чек и площадь сделки',
                  desc: 'Общая выручка и площадь новых жилых договоров за окно оценки, делённые на количество этих ДДУ.',
                  formula: `${fmtPriceMln(fm.demand_total_price)} ÷ ${fmtNum(fm.demand_total_ddu, 1)} ДДУ = ${fmtPriceMln(kpis.avg_deal_price)}`,
                  meta: `Средний лот: ${fmtNum(fm.demand_total_area, 1)} м² ÷ ${fmtNum(fm.demand_total_ddu, 1)} ДДУ = ${fmtNum(kpis.avg_deal_area, 1)} м²`,
                }
              : {
                  title: 'Средний чек и площадь сделки',
                  desc: 'Считается как отношение выручки новых жилых ДДУ к их числу.',
                  formula: 'Нет данных о новых сделках в радиусе',
                },
        }
      )
    );

    kpiGrid.append(
      makeKpiCard(
        'Объектов в радиусе',
        String(kpis.objects_total),
        `строятся: ${kpis.objects_building ?? 0} · сданы: ${kpis.objects_ready ?? 0} · с ДДУ: ${kpis.objects_with_sales ?? 0}`,
        {
          key: 'objects_count',
          scope: 'area',
          formulaSpec: () => ({
            title: 'Выборка новостроек в радиусе',
            desc: 'Все объекты из базы ЕИСЖС, расстояние до которых от выбранной точки по формуле Хаверсина не превышает заданный радиус.',
            formula: `Сданы (${kpis.objects_ready ?? 0}) + строятся (${kpis.objects_building ?? 0}) = ${kpis.objects_total} ЖК`,
            meta: `Раздел 19.7 ПД (продажи) заполнен у ${kpis.objects_with_sales ?? 0} из ${kpis.objects_total} ЖК`,
          }),
        }
      )
    );

    const stockSubParts = [];
    if (kpis.total_lots) stockSubParts.push(`всего ${fmtInt(kpis.total_lots)} кв.`);
    if (kpis.avg_lot_area) stockSubParts.push(`ср. ${fmtNum(kpis.avg_lot_area, 1)} м²`);
    kpiGrid.append(
      makeKpiCard(
        'Распроданность',
        kpis.sell_through_pct != null ? `${fmtNum(kpis.sell_through_pct, 1)}%` : '—',
        stockSubParts.join(' · '),
        {
          key: 'sell_through',
          scope: 'area',
          formulaSpec: () =>
            kpis.sell_through_pct != null && fm.sell_through_sold && fm.sell_through_total
              ? {
                  title: 'Распроданность жилого фонда',
                  desc: 'Отношение проданных жилых ДДУ к общему числу квартир в проектах (учитываются только ЖК, где есть и квартирография, и отчёты о продажах).',
                  formula: `${fmtInt(fm.sell_through_sold)} ДДУ ÷ ${fmtInt(fm.sell_through_total)} кв. × 100% = ${fmtNum(kpis.sell_through_pct, 1)}%`,
                  meta: `В расчёте ${fm.sell_through_objects} ЖК · Всего в квартирографии радиуса: ${fmtInt(kpis.total_lots)} кв.`,
                }
              : {
                  title: 'Распроданность жилого фонда',
                  desc: 'Требует одновременного наличия квартирографии и отчётов о продажах по ЖК.',
                  formula: 'Недостаточно данных по квартирографии или ДДУ',
                },
        }
      )
    );

    if (kpis.commercial_avg_m2 || kpis.parking_avg_unit_price) {
      if (kpis.commercial_avg_m2) {
        kpiGrid.append(
          makeKpiCard(
            'Нежилые (коммерция)',
            `${fmtInt(kpis.commercial_avg_m2)} ₽/м²`,
            kpis.commercial_sold_count ? `продано ${fmtInt(kpis.commercial_sold_count)} ДДУ` : '',
            {
              key: 'commercial',
              scope: 'area',
              formulaSpec: () => ({
                title: 'Средняя цена коммерческих помещений',
                desc: 'Суммарная выручка по проданным нежилым помещениям (офисы, ритейл) из последних деклараций ЖК, делённая на их площадь.',
                formula:
                  fm.comm_total_price && fm.comm_total_area
                    ? `${fmtPriceMln(fm.comm_total_price)} ÷ ${fmtNum(fm.comm_total_area, 1)} м² = ${fmtInt(kpis.commercial_avg_m2)} ₽/м²`
                    : `${fmtInt(kpis.commercial_avg_m2)} ₽/м²`,
                meta: `По данным ${fm.comm_objects || 0} ЖК · Всего ${fmtInt(kpis.commercial_sold_count)} ДДУ`,
              }),
            }
          )
        );
      }
      if (kpis.parking_avg_unit_price) {
        kpiGrid.append(
          makeKpiCard(
            'Машино-места',
            fmtPriceMln(kpis.parking_avg_unit_price),
            kpis.parking_sold_count ? `продано ${fmtInt(kpis.parking_sold_count)} шт.` : '',
            {
              key: 'parking',
              scope: 'area',
              formulaSpec: () => ({
                title: 'Средняя цена машино-места',
                desc: 'Общая сумма проданных машино-мест из последних валидных деклараций ЖК, делённая на количество проданных мест.',
                formula:
                  fm.park_total_price && kpis.parking_sold_count
                    ? `${fmtPriceMln(fm.park_total_price)} ÷ ${fmtInt(kpis.parking_sold_count)} шт. = ${fmtPriceMln(kpis.parking_avg_unit_price)}`
                    : fmtPriceMln(kpis.parking_avg_unit_price),
                meta: `По данным ${fm.park_objects || 0} ЖК`,
              }),
            }
          )
        );
      }
    }

    wrap.append(kpiGrid);

    // 2. Чипы сроков ввода
    if (Array.isArray(data.delivery_breakdown) && data.delivery_breakdown.length) {
      const chipsWrap = document.createElement('div');
      chipsWrap.className = 'area-delivery-chips';
      const cap = document.createElement('span');
      cap.className = 'area-chips-label';
      cap.textContent = 'Сроки ввода:';
      chipsWrap.append(cap);

      data.delivery_breakdown.forEach((item) => {
        const chip = document.createElement('span');
        chip.className = 'area-chip';
        chip.textContent = `${item.label}: ${item.count}`;
        chipsWrap.append(chip);
      });
      wrap.append(chipsWrap);
    }

    // 3. Графики
    const chartData = data.chart_data || {};

    function appendChartSection(title, builder, svgFallback, emptyMessage, options = {}) {
      const sec = document.createElement('section');
      sec.className = 'object-stats-chart';
      const head = document.createElement('div');
      head.className = 'chart-heading';
      head.setAttribute('role', 'heading');
      head.setAttribute('aria-level', '3');

      if (options.toggle) {
        head.classList.add('chart-heading-with-toggle');
        const titleSpan = document.createElement('span');
        titleSpan.textContent = title;
        head.append(titleSpan, options.toggle);
      } else {
        head.textContent = title;
      }
      sec.append(head);

      const body = document.createElement('div');
      body.className = 'chart-section-body';
      sec.append(body);

      if (window.Chart && builder) {
        builder(body);
        if (!body.querySelector('canvas') && !body.querySelector('.muted')) {
          renderChartEmpty(body, emptyMessage);
        }
      } else if (svgFallback) {
        const legacy = document.createElement('div');
        legacy.innerHTML = svgFallback;
        body.append(...legacy.childNodes);
      } else {
        renderChartEmpty(body, emptyMessage);
      }
      wrap.append(sec);
      return { sec, body };
    }

    appendChartSection(
      'Динамика цены м² в локации',
      (body) => {
        const canvas = createChartCanvas(body, 'chart-canvas-line');
        const chart = buildPriceDynamicsChart(canvas, chartData.price_dynamics);
        if (!chart) { canvas.parentNode.remove(); renderChartEmpty(body, 'Нет данных о продажах'); }
      },
      data.price_svg,
      'Нет данных о продажах'
    );

    appendChartSection(
      'Объём продаж (ДДУ по месяцам)',
      (body) => {
        const canvas = createChartCanvas(body, 'chart-canvas-bar');
        const chart = buildSalesVolumeChart(canvas, chartData.sales_volume);
        if (!chart) { canvas.parentNode.remove(); renderChartEmpty(body, 'Нет данных по объёму сделок'); }
      },
      data.demand_svg,
      'Нет данных по объёму сделок'
    );

    appendChartSection(
      'Оценка цены м² по комнатности',
      (body) => {
        const canvas = createChartCanvas(body, 'chart-canvas-hbar');
        const chart = buildRoomPricesChart(canvas, chartData.room_prices);
        if (!chart) { canvas.parentNode.remove(); renderChartEmpty(body, 'Недостаточно данных для оценки ₽/м² по комнатности'); }
      },
      data.rooms_svg,
      'Недостаточно данных для оценки ₽/м² по комнатности'
    );

    const invToggle = document.createElement('div');
    invToggle.className = 'chart-mode-toggle';
    const invCountBtn = document.createElement('button');
    invCountBtn.type = 'button';
    invCountBtn.className = 'chart-mode-btn' + (areaInventoryMode === 'count' ? ' is-active' : '');
    invCountBtn.textContent = 'Квартиры (шт / %)';
    const invAreaBtn = document.createElement('button');
    invAreaBtn.type = 'button';
    invAreaBtn.className = 'chart-mode-btn' + (areaInventoryMode === 'area' ? ' is-active' : '');
    invAreaBtn.textContent = 'Площадь (м² / %)';
    invToggle.append(invCountBtn, invAreaBtn);

    const invSection = appendChartSection(
      'Квартирография (структура предложения)',
      (body) => {
        const canvas = createChartCanvas(body, 'chart-canvas-hbar');
        const chart = buildLotStructureChart(canvas, chartData.lot_structure, areaInventoryMode);
        if (!chart) { canvas.parentNode.remove(); renderChartEmpty(body, 'Нет данных по квартирографии'); }
      },
      data.inventory_svg,
      'Нет данных по квартирографии',
      { toggle: invToggle }
    );

    function rebuildInventoryChart() {
      const body = invSection.body;
      body.querySelectorAll('.chart-canvas-wrap, .chart-empty').forEach((el) => el.remove());
      // destroy only chart instances whose canvas was inside body
      chartInstances = chartInstances.filter((ch) => {
        if (body.contains(ch.canvas)) {
          try { ch.destroy(); } catch (_) { /* noop */ }
          return false;
        }
        return true;
      });
      if (window.Chart && chartData.lot_structure) {
        const canvas = createChartCanvas(body, 'chart-canvas-hbar');
        const chart = buildLotStructureChart(canvas, chartData.lot_structure, areaInventoryMode);
        if (!chart) { canvas.parentNode.remove(); renderChartEmpty(body, 'Нет данных по квартирографии'); }
      } else if (data.inventory_svg) {
        const legacy = document.createElement('div');
        legacy.innerHTML = data.inventory_svg;
        body.append(...legacy.childNodes);
      } else {
        renderChartEmpty(body, 'Нет данных по квартирографии');
      }
    }

    invCountBtn.addEventListener('click', () => {
      if (areaInventoryMode === 'count') return;
      areaInventoryMode = 'count';
      invCountBtn.classList.add('is-active');
      invAreaBtn.classList.remove('is-active');
      rebuildInventoryChart();
    });
    invAreaBtn.addEventListener('click', () => {
      if (areaInventoryMode === 'area') return;
      areaInventoryMode = 'area';
      invAreaBtn.classList.add('is-active');
      invCountBtn.classList.remove('is-active');
      rebuildInventoryChart();
    });

    // 4. Таблица ЖК
    wrap.append(renderObjectsTable(data.objects_table || []));

    bodyEl.append(wrap);
    FormulaPopover.syncScope('area', wrap);
  }

  async function loadObject(id, name) {
    window.clearTimeout(areaReloadTimer);
    currentController?.abort();
    showLoading(name, 'object');
    const controller = new AbortController();
    currentController = controller;
    try {
      const response = await fetch(objectEndpoint(id), {
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      });
      if (!response.ok) {
        if (response.status === 404) {
          throw new Error('Для этого объекта пока нет статистики.');
        }
        throw new Error(`Сервер вернул ошибку ${response.status}`);
      }
      const data = await response.json();
      if (currentController !== controller) return;
      renderObjectCharts(data);
    } catch (error) {
      if (error.name === 'AbortError') return;
      if (currentController !== controller) return;
      showError(error.message);
    }
  }

  async function loadArea(lat, lng, radius) {
    window.clearTimeout(areaReloadTimer);
    currentController?.abort();
    showLoading(`Аналитика в радиусе ${fmtRadius(radius)}`, 'area');
    const controller = new AbortController();
    currentController = controller;
    try {
      const response = await fetch(areaEndpoint(lat, lng, radius), {
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      });
      if (!response.ok) {
        throw new Error(`Сервер вернул ошибку ${response.status}`);
      }
      const data = await response.json();
      if (currentController !== controller) return;
      renderAreaStats(data);
    } catch (error) {
      if (error.name === 'AbortError') return;
      if (currentController !== controller) return;
      showError(error.message);
    }
  }

  function updateAreaButton() {
    const btn = document.getElementById('area-stats-btn');
    if (!btn) return;
    btn.hidden = !currentPoint;
    btn.title = `Сводная аналитика в радиусе ${fmtRadius(currentRadius)}`;
    btn.setAttribute(
      'aria-expanded',
      String(Boolean(currentMode === 'area' && overlay && !overlay.hidden))
    );
  }

  window.addEventListener('themechange', () => {
    if (!overlay || overlay.hidden) return;
    if (currentMode === 'object' && lastRenderedObjectData) {
      clearDynamicContent();
      renderObjectCharts(lastRenderedObjectData);
    } else if (currentMode === 'area' && lastRenderedAreaData) {
      clearDynamicContent();
      renderAreaStats(lastRenderedAreaData);
    }
  });

  // События карты и панели
  window.addEventListener('analysispointchange', (event) => {
    currentPoint = event.detail;
    updateAreaButton();
    if (currentMode === 'area' && overlay && !overlay.hidden) {
      loadArea(currentPoint.lat, currentPoint.lng, currentRadius);
    } else if (backBtn && currentMode === 'object') {
      backBtn.hidden = false;
    }
  });

  window.addEventListener('analysisradiuschange', (event) => {
    currentRadius = event.detail.radius;
    updateAreaButton();
    if (currentMode === 'area' && currentPoint && overlay && !overlay.hidden) {
      window.clearTimeout(areaReloadTimer);
      areaReloadTimer = window.setTimeout(() => {
        if (currentMode === 'area' && currentPoint && overlay && !overlay.hidden) {
          loadArea(currentPoint.lat, currentPoint.lng, currentRadius);
        }
      }, 260);
    }
  });

  window.addEventListener('analysispointreset', () => {
    currentPoint = null;
    updateAreaButton();
    hide();
  });

  // Клик по маркеру на карте
  window.addEventListener('objectmarkerselect', (event) => {
    const id = event.detail?.id;
    if (id == null) return;
    const card = document.querySelector(
      `.object-card[data-object-id="${CSS.escape(String(id))}"]`
    );
    const name = card?.querySelector('h3')?.textContent?.trim();
    loadObject(id, name);
  });

  function init() {
    const slider = document.getElementById('radius-slider');
    const initialRadius = Number(slider?.getAttribute('aria-valuenow'));
    if (Number.isFinite(initialRadius) && initialRadius >= 100) {
      currentRadius = initialRadius;
    }

    const areaBtn = document.getElementById('area-stats-btn');
    if (areaBtn) {
      areaBtn.addEventListener('click', () => {
        if (!currentPoint) return;
        if (currentMode === 'area' && overlay && !overlay.hidden) {
          hide();
          return;
        }
        loadArea(currentPoint.lat, currentPoint.lng, currentRadius);
      });
    }
    updateAreaButton();

    const list = document.getElementById('object-list');
    if (!list) return;
    list.addEventListener('click', (e) => {
      if (e.target.closest('[data-formula-trigger]')) return;
      const card = e.target.closest('.object-card');
      if (!card) return;
      FormulaPopover.close(true);
      const id = card.dataset.objectId;
      const name = card.querySelector('h3')?.textContent?.trim();
      loadObject(id, name);
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.ObjectStatsOverlay = Object.freeze({
    show: loadObject,
    showArea: loadArea,
    hide,
  });
})();