'use strict';

/* Local CPI plots. Table cells and tooltips always use the recorded values. */
window.NewPatResultCurves = function createResultCurves({
  t, esc, absent, number, format, notice, empty, button, tableView, settings,
}) {
  const views = new Map();
  let nextId = 0;

  function curveDefinition(table) {
    const keys = new Set(table.columns.map(column => column.key));
    const present = names => names.filter(key => keys.has(key));
    if (keys.has('Min_child_reads') && keys.has('Log10_CPI')) {
      return {
        xkey: 'Min_child_reads', ykey: 'Log10_CPI',
        endkey: keys.has('Through_min_child_reads') ? 'Through_min_child_reads' : null,
        xlabel: t('childReadThreshold'),
        counts: present(['N_sites', 'Matching_sites', 'Mismatching_sites']),
        combinedCounts: present(['Matching_sites', 'Mismatching_sites']),
      };
    }
    if (keys.has('Iteration') && keys.has('log_CPI')) {
      return {
        xkey: 'Iteration', ykey: 'log_CPI', endkey: null, xlabel: t('fetalReadThreshold'),
        counts: present(['NotMismatch', 'Mismatch']),
        combinedCounts: present(['NotMismatch', 'Mismatch']),
      };
    }
    return null;
  }

  function curvePointDetails(table, row, {xkey, xlabel, endkey}) {
    const threshold = esc(row[xkey]) + (endkey ? '–' + esc(row[endkey]) : '');
    const details = table.columns.filter(({key}) => key !== xkey && key !== endkey).map(({key, label}) => {
      const value = absent(row[key]) ? `${esc(row[key] ?? '—')} · ${t('notAvailable')}` : esc(row[key]);
      return `<div><dt>${esc(label || key)}</dt><dd data-curve-value="${esc(key)}">${value}</dd></div>`;
    });
    const help = endkey ? `<p>${t('inclusiveIntervals')}</p>` : '';
    return `<b>${esc(xlabel)}: ${threshold}</b><dl>${details.join('')}</dl>${help}`;
  }

  function positionTooltip(tooltip, container, point, event) {
    const bounds = container.getBoundingClientRect?.();
    if (!bounds) return;
    const mark = point.getBoundingClientRect?.();
    const x = Number.isFinite(event?.clientX) ? event.clientX : (mark?.left ?? bounds.left) + 10;
    const y = Number.isFinite(event?.clientY) ? event.clientY : (mark?.bottom ?? bounds.top);
    tooltip.style.left = Math.max(8, Math.min(x - bounds.left + 12, Math.max(8, bounds.width - 340))) + 'px';
    const height = tooltip.getBoundingClientRect?.().height || 0;
    const below = y - bounds.top + 14;
    const above = y - bounds.top - height - 14;
    tooltip.style.top = Math.max(30, bounds.height && below + height > bounds.height ? above : below) + 'px';
  }

  function chartPoint(target) {
    const point = target?.closest?.('[data-curve-point]');
    const container = point?.closest?.('[data-curve-chart]');
    const id = container?.dataset.curveChart;
    const view = id && views.get(id);
    if (!view) return null;
    const index = Number(point.dataset.curvePoint);
    if (!view.rows[index]) return null;
    // The points live only as long as this chart. Reuse the list across events.
    view.points ??= container.querySelectorAll('[data-curve-point]');
    return {point, index, container, view, tooltip: document.getElementById(id + '-tooltip')};
  }

  function showCurvePoint(target, event) {
    const hit = chartPoint(target);
    if (!hit) return false;
    const {point, index, container, view, tooltip} = hit;
    // Scrolling can generate mouseover/out without the mouse actually moving.
    if (event?.type === 'mousemove') {
      if (tooltip.dataset.hoverPoint === point.dataset.curvePoint) return true;
      tooltip.dataset.hoverPoint = point.dataset.curvePoint;
    } else {
      delete tooltip.dataset.hoverPoint;
    }
    if (view.active !== index) {
      const previous = view.points[view.active ?? 0];
      if (previous !== point) {
        previous.setAttribute('tabindex', '-1');
        previous.classList.toggle('selected', false);
      }
      point.setAttribute('tabindex', '0');
      point.classList.toggle('selected', true);
      view.active = index;
      tooltip.innerHTML = curvePointDetails(view.table, view.rows[index], view.definition);
    }
    tooltip.hidden = false;
    positionTooltip(tooltip, container, point, event);
    return true;
  }

  function hideCurvePoint(target, hoverOnly = false) {
    const hit = chartPoint(target);
    if (!hit) return;
    const {tooltip, point} = hit;
    if (hoverOnly && tooltip.dataset.hoverPoint !== point.dataset.curvePoint) return;
    delete tooltip.dataset.hoverPoint;
    tooltip.hidden = true;
  }

  function curveKey(event) {
    const hit = chartPoint(event.target);
    if (!hit) return false;
    const {point, index, view} = hit;
    const last = view.points.length - 1;
    const positions = {
      Home: 0, End: last, ArrowLeft: index - 1, ArrowDown: index - 1,
      ArrowRight: index + 1, ArrowUp: index + 1,
    };
    if (event.key === 'Escape') {
      hideCurvePoint(point);
    } else if (Object.hasOwn(positions, event.key)) {
      const next = view.points[Math.max(0, Math.min(last, positions[event.key]))];
      // focusin shows the details, except at a boundary where focus stays put.
      if (document.activeElement === next) showCurvePoint(next);
      else next.focus();
    } else {
      return false;
    }
    event.preventDefault();
    return true;
  }

  function bind() {
    document.addEventListener('mousemove', event => showCurvePoint(event.target, event));
    document.addEventListener('focusin', event => showCurvePoint(event.target));
    document.addEventListener('mouseout', event => {
      const point = event.target.closest?.('[data-curve-point]');
      if (point && !point.contains?.(event.relatedTarget)) hideCurvePoint(point, true);
    });
    document.addEventListener('focusout', event => hideCurvePoint(event.target));
  }

  function validThreshold(row, {xkey, endkey}) {
    const start = number(row[xkey]);
    if (!Number.isSafeInteger(start) || start < 0) return false;
    if (!endkey) return true;
    const end = number(row[endkey]);
    return Number.isSafeInteger(end) && end >= start;
  }

  function plotValue(row, key, definition) {
    const value = number(row[key]);
    if (definition.counts.includes(key) && (!Number.isSafeInteger(value) || value < 0)) return null;
    return value;
  }

  function recordedGuides(file) {
    const candidates = settings().filter(item =>
      item.module === 'cpin' && (!file?.marker || item.marker === file.marker)
    );
    const setting = candidates.find(item => file?.step_id && item.step_id === file.step_id)
      || (candidates.length === 1 ? candidates[0] : null);
    const recorded = setting?.document?.parameters;
    const lower = number(recorded?.log_cpi_lower);
    const upper = number(recorded?.log_cpi_upper);
    return lower !== null && upper !== null && lower < upper ? {lower, upper} : null;
  }

  function combinedCurveScale(table, definition) {
    if (definition.combinedCounts.length !== 2) return null;
    // The full table fixes the scale across pages. Do not spread an unbounded
    // number of rows into Math.min/max or allocate all values a second time.
    let low = Infinity;
    let high = -Infinity;
    let countMax = 1;
    for (const row of table.scaleRows || table.rows) {
      if (!validThreshold(row, definition)) continue;
      const log = number(row[definition.ykey]);
      if (log !== null) {
        low = Math.min(low, log);
        high = Math.max(high, log);
      }
      for (const key of definition.combinedCounts) {
        const value = plotValue(row, key, definition);
        if (value !== null) countMax = Math.max(countMax, value);
      }
    }
    if (definition.xkey === 'Iteration') {
      high = Math.max(high, countMax);
      return {
        low: Math.min(0, low), high, scale: 1, offset: 0, countMax: high,
        identity: true, guidesKnown: true,
      };
    }
    if (low === Infinity) return null;
    const guides = recordedGuides(table.file);
    if (guides) {
      low = Math.min(low, guides.lower);
      high = Math.max(high, guides.upper);
    }
    if (low === high) {
      low -= .5;
      high += .5;
    }
    const scale = (high - low) / countMax;
    return {low, high, scale, offset: low, countMax, identity: false, guidesKnown: Boolean(guides)};
  }

  const W = 740, H = 280, left = 85, top = 30, bottom = 55;
  const fractions = [0, .25, .5, .75, 1];

  function panelAxes(rows, series, definition, counts, combined) {
    const {xkey, endkey} = definition;
    const xs = rows.flatMap(row => endkey ? [Number(row[xkey]), Number(row[endkey])] : [Number(row[xkey])]);
    const ys = rows.flatMap(row =>
      series.map(item => plotValue(row, item.key, definition)).filter(value => value !== null)
    );
    let xmin = Math.min(...xs), xmax = Math.max(...xs);
    if (xmin === xmax) {
      xmin -= .5;
      xmax += .5;
    }
    let ymin = combined ? combined.low : Math.min(...ys);
    let ymax = combined ? combined.high : Math.max(...ys);
    if (counts) {
      ymin = Math.min(0, ymin);
      ymax = Math.max(1, ymax);
    } else {
      const pad = ymin === ymax ? 1 : (ymax - ymin) * .12;
      ymin -= pad;
      ymax += pad;
    }
    if (!Number.isFinite(ymax - ymin) || ymax <= ymin) return null;
    if (combined && (!Number.isFinite(combined.scale) || combined.scale <= 0)) return null;
    const right = combined ? 85 : 25;
    const X = value => left + (value - xmin) / (xmax - xmin) * (W - left - right);
    const Y = value => top + (ymax - value) / (ymax - ymin) * (H - top - bottom);
    const ordinate = (key, value) =>
      Y(combined && key !== definition.ykey ? value * combined.scale + combined.offset : value);
    return {X, Y, ordinate, right, ymin, ymax, xs, counts, combined};
  }

  function axisMarkup({X, Y, right, ymin, ymax, xs, counts, combined}) {
    const gridValues = new Set(fractions.map(f => {
      const value = ymin + (ymax - ymin) * f;
      return counts ? Math.round(value) : value;
    }));
    const grid = [...gridValues].map(value =>
      `<line class="chart-grid" x1="${left}" x2="${W-right}" y1="${Y(value)}" y2="${Y(value)}"/>` +
      `<text x="${left-10}" y="${Y(value)+4}" text-anchor="end">${format(value, counts ? 0 : 2)}</text>`
    ).join('');
    const rightTicks = combined ? [...new Set(fractions.map(f => Math.round(combined.countMax * f)))].map(value =>
      `<text class="curve-right-tick" x="${W-right+10}" y="${Y(value*combined.scale+combined.offset)+4}" ` +
      `text-anchor="start">${format(value, 0)}</text>`
    ).join('') : '';
    const unique = [...new Set(xs)].sort((a, b) => a - b);
    const tickValues = unique.length < 8 ? unique : [unique[0], unique[Math.floor(unique.length / 2)], unique.at(-1)];
    // Recorded intervals can be much wider than their neighbours. Keep both
    // endpoints and omit crowded labels without discarding any data points.
    let previous = -Infinity;
    const ticks = tickValues.filter((value, index) => {
      const x = X(value);
      if (index && index < tickValues.length - 1 && (x - previous < 60 || X(unique.at(-1)) - x < 60)) return false;
      previous = x;
      return true;
    }).map(value =>
      `<text x="${X(value)}" y="${H-bottom+23}" text-anchor="middle">${format(value, 0)}</text>`
    ).join('');
    return grid + rightTicks + ticks;
  }

  function connectors(points, series, definition, {X, ordinate, combined}) {
    const {xkey, endkey} = definition;
    if (!combined || endkey) return '';
    return series.map(({key, color}) => {
      const segments = [];
      for (let i = 1; i < points.length; i++) {
        const previous = points[i - 1], row = points[i];
        const start = Number(previous[xkey]), end = Number(row[xkey]);
        const a = plotValue(previous, key, definition), b = plotValue(row, key, definition);
        if (end !== start + 1 || a === null || b === null) continue;
        segments.push(`M${X(start)},${ordinate(key, a)} L${X(end)},${ordinate(key, b)}`);
      }
      if (!segments.length) return '';
      const dash = key === 'Mismatch' ? ' stroke-dasharray="5 3"' : '';
      return `<path class="curve-connector" data-curve-series="${esc(key)}" style="stroke:${color}" ` +
        `d="${segments.join(' ')}"${dash}/>`;
    }).join('');
  }

  function mark(row, {key, color}, definition, {X, ordinate}) {
    const value = plotValue(row, key, definition);
    if (value === null) return '';
    const x = X(Number(row[definition.xkey]));
    const y = ordinate(key, value);
    const dot = position => `<circle data-curve-series="${esc(key)}" class="curve-dot" ` +
      `style="fill:${color}" cx="${position}" cy="${y}" r="4"/>`;
    const point = dot(x) + `<circle class="curve-hit-dot" cx="${x}" cy="${y}" r="9"/>`;
    if (!definition.endkey) return point;
    const end = X(Number(row[definition.endkey]));
    const line = key === definition.ykey ? 'curve-line' : 'site-curve-line';
    const dash = ['Mismatch', 'Mismatching_sites'].includes(key) ? ' stroke-dasharray="5 3"' : '';
    const path = `M${x},${y} L${end},${y}`;
    return `<path data-curve-series="${esc(key)}" class="${line}" style="stroke:${color}" d="${path}"${dash}/>` +
      `<path class="curve-hit" d="${path}"/>` + point + dot(end);
  }

  function pointMarkup(id, points, series, definition, axes) {
    const {xlabel, xkey, endkey} = definition;
    return points.map((row, index) => {
      const threshold = xlabel + ': ' + row[xkey] + (endkey ? '–' + row[endkey] : '');
      const values = series.map(item => item.label + ': ' + (row[item.key] ?? t('notAvailable')));
      const label = [threshold, ...values].join('; ');
      const marks = series.map(item => mark(row, item, definition, axes)).join('');
      return `<g class="curve-point" data-curve-point="${index}" tabindex="${index === 0 ? '0' : '-1'}" ` +
        `role="button" aria-label="${esc(label)}" aria-describedby="${id}-tooltip">${marks}</g>`;
    }).join('');
  }

  function seriesColor(key, definition) {
    if (key === definition.ykey) return '#000000';
    if (['Mismatch', 'Mismatching_sites'].includes(key)) return '#C46B00';
    return key === 'N_sites' ? '#536d9c' : '#008A38';
  }

  function medianIndex(table) {
    // This is the rounded maternal read threshold recorded for this exact
    // family/panel. Neither a percentage nor the middle row can replace it.
    const median = table.file?.median_fetal_reads;
    if (!Number.isSafeInteger(median) || median < 0 || curveDefinition(table)?.xkey !== 'Iteration') return -1;
    return table.rows.findIndex(row => number(row.Iteration) === median);
  }

  function renderPanel(table, rows, definition, {keys, label, counts = false}, combined) {
    const series = keys.map(key => ({
      key, label: table.columns.find(column => column.key === key)?.label || key,
      color: seriesColor(key, definition),
    }));
    const points = rows.filter(row => keys.some(key => plotValue(row, key, definition) !== null));
    if (!points.length) return `<h4>${esc(label)}</h4>` + empty(t('curveEmpty'));
    // Keep an iteration on the x axis even if one of its values is NA.
    const axes = panelAxes(rows, series, definition, counts, combined);
    if (!axes) return notice(t('curveScaleUnavailable'), 'warning');

    const id = 'curve-' + (++nextId);
    views.set(id, {table, rows: points, definition});
    let legend = series.map(item =>
      `<span><i style="background:${item.color}"></i>${esc(item.label)}</span>`
    ).join('');
    let guide = '';
    if (medianIndex(table) >= 0) {
      const median = table.file.median_fetal_reads;
      const x = axes.X(median);
      const caption = esc(t('medianReadThreshold') + ' · ' + format(median, 0));
      legend += `<span><i class="median-key"></i>${caption}</span>`;
      guide = `<line class="curve-median" x1="${x}" x2="${x}" y1="${top}" y2="${H-bottom}">` +
        `<title>${caption}</title></line>`;
    }
    const rightLabel = combined
      ? `<text class="curve-right-label" x="${W-17}" y="17" text-anchor="end">${t('siteCounts')}</text>` : '';
    return `<figure class="interactive-curve" data-curve-chart="${id}"><figcaption>${esc(label)}</figcaption>` +
      `<div class="curve-legend">${legend}</div><div class="chart-scroll">` +
      `<svg viewBox="0 0 ${W} ${H}" class="curve-chart" role="group" aria-label="${esc(label + ' · ' + definition.xlabel)}">` +
      `<title>${esc(label)}</title>` + axisMarkup(axes) + guide + connectors(points, series, definition, axes) +
      pointMarkup(id, points, series, definition, axes) +
      `<text x="17" y="17">${esc(combined ? 'log₁₀(CPI)' : label)}</text>` + rightLabel +
      `<text x="${W/2}" y="${H-8}" text-anchor="middle">${esc(definition.xlabel)}</text></svg></div>` +
      `<div id="${id}-tooltip" class="curve-tooltip" role="tooltip" aria-live="polite" hidden></div></figure>`;
  }

  function curveHelp(table, definition, combined) {
    let axes = '';
    if (combined) {
      const identity = table.columns.some(c => c.key === 'N_sites_HET_child')
        ? 'prenatalValidSitesAxes' : 'combinedIdentityAxes';
      const text = t(combined.identity ? identity : 'combinedAffineAxes');
      const guides = combined.guidesKnown ? '' : ' ' + t('combinedNoGuides');
      axes = `<p class="help combined-axis-help">${text}${guides}</p>`;
    }
    const detail = definition.endkey ? 'inclusiveIntervals' : combined ? 'combinedConnectors' : 'discreteThresholds';
    return axes + `<p class="help curve-help">${t('curveInteraction')} ${t('curveHelp')} ${t(detail)} ${t('curveOriginalHelp')}</p>`;
  }

  function curveChart(table, mode = 'separate') {
    const definition = curveDefinition(table);
    if (!definition) return notice(t('curveUnsupported'), 'warning');
    const {ykey, counts, combinedCounts} = definition;
    const rows = table.rows.filter(row => validThreshold(row, definition));
    const combined = mode === 'combined' ? combinedCurveScale(table, definition) : null;
    if (mode === 'combined' && !combined) {
      return notice(t('combinedUnavailable'), 'warning') + curveChart(table, 'separate');
    }
    const panels = combined
      ? [{keys: [ykey, ...combinedCounts], label: t('combinedCurve')}]
      : [{keys: [ykey], label: 'log₁₀(CPI)'}];
    if (!combined && counts.length) panels.push({keys: counts, label: t('siteCounts'), counts: true});
    const charts = panels.map(panel => renderPanel(table, rows, definition, panel, combined)).join('');
    const missing = rows.some(row =>
      number(row[ykey]) === null || counts.some(key => plotValue(row, key, definition) === null)
    );
    let warnings = missing || rows.length < table.rows.length ? notice(t('curveInvalidValues'), 'warning') : '';
    if (table.has_more) {
      const partial = t('curveTruncated').replace('{shown}', format(table.rows.length, 0))
        .replace('{total}', format(table.total, 0));
      warnings += notice(partial, 'warning');
    }
    return charts + curveHelp(table, definition, combined) + warnings;
  }

  function viewOptions(table, mode) {
    const canCombine = curveDefinition(table)?.combinedCounts.length === 2;
    const buttons = ['separate', 'combined'].map(value => {
      const disabled = value === 'combined' && !canCombine ? 'disabled' : '';
      const label = t(value === 'combined' ? 'combinedCurve' : 'separateCurves');
      return `<button class="button small ${mode === value ? 'primary' : ''}" data-action="curve-mode" ` +
        `data-id="${esc(table.file.id)}" data-mode="${value}" aria-pressed="${mode === value}" ${disabled}>${label}</button>`;
    });
    return `<div class="actions curve-view-options" role="group" aria-label="${t('curveView')}">${buttons.join('')}</div>`;
  }

  const pageSize = 1000;

  function pager(table, page, total) {
    if (total <= pageSize) return '';
    const {id} = table.file;
    const start = page * pageSize;
    const end = Math.min(start + pageSize, total);
    const range = `${format(start + 1, 0)}–${format(end, 0)} / ${format(total, 0)}`;
    const control = (label, index, disabled) =>
      `<button class="button small" data-action="curve-page" data-id="${esc(id)}" ` +
      `data-page="${index}" ${disabled ? 'disabled' : ''}>${t(label)}</button>`;
    const target = Math.floor(medianIndex(table) / pageSize);
    const median = target < 0 ? '' : control('goToMedian', target, target === page);
    return `<div class="pager"><span>${t('curvePageRows')}: ${range}</span><div class="actions">` +
      median + control('previous', page - 1, page === 0) + control('next', page + 1, end === total) + '</div></div>';
  }

  function renderCurve(table, modes, pages, standalone = false) {
    if (table.error) return notice(table.error, 'warning');
    const {id, cutoff} = table.file;
    const mode = modes[id] || 'separate';
    const total = table.rows.length;
    const page = Math.min(pages[id] || 0, Math.max(0, Math.ceil(total / pageSize) - 1));
    const offset = page * pageSize;
    const shown = {
      ...table, offset, scaleRows: table.rows,
      rows: table.rows.slice(offset, offset + pageSize),
      row_numbers: table.row_numbers?.slice(offset, offset + pageSize),
    };
    const chart = viewOptions(table, mode) + pager(table, page, total) + curveChart(shown, mode);
    if (standalone) return chart;
    const title = t('curves') + (cutoff ? ' · ' + esc(cutoff) : '');
    const exportHtml = total && !table.has_more && curveDefinition(table)?.combinedCounts.length === 2
      ? button(t('exportCurveHtml'), 'export-curve', {id}, 'small', 'download') : '';
    return `<section class="section-gap"><div class="section-title"><h3>${title}</h3>` +
      '<div class="actions">' + exportHtml + button(t('download'), 'export-file', {id}, 'small', 'download') +
      '</div></div>' + chart +
      `<details class="disclosure"><summary>${t('details')}</summary><div class="details-body">` +
      tableView(shown, {compact: true, all: true}) + button(t('open'), 'open-file', {id}, 'small', 'arrow') +
      '</div></details></section>';
  }

  return {
    bind, reset: () => views.clear(), showCurvePoint, curveKey,
    curveDefinition, curvePointDetails, combinedCurveScale, curveChart, renderCurve,
  };
};
