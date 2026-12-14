/* Entry point only for a saved, self-contained chart. No desktop API is available. */
(() => {
  'use strict';
  const data = JSON.parse(document.getElementById('curve-data').textContent);
  const viewer = document.getElementById('viewer');
  const i18n = window.NewPatI18n;
  i18n.setLanguage(document.documentElement.lang);
  const t = key => i18n.t(key);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));
  const absent = value => value == null || value === '' || value === 'NA' || value === 'NaN';
  const number = value => absent(value) || !Number.isFinite(Number(value)) ? null : Number(value);
  const format = (value, digits) => new Intl.NumberFormat(i18n.language === 'en' ? 'en-GB' : 'it-IT',
    {maximumFractionDigits: digits}).format(value);
  const notice = message => '<div class="notice warning">' + esc(message) + '</div>';
  const chart = window.NewPatResultCurves({
    t, esc, absent, number, format, notice, empty: notice, settings: () => data.settings,
  });
  const modes = {chart: 'combined'}, pages = {chart: 0};
  function render() {
    chart.reset();
    viewer.innerHTML = chart.renderCurve(data.table, modes, pages, true);
  }
  chart.bind();
  document.addEventListener('keydown', chart.curveKey);
  viewer.addEventListener('click', event => {
    if (chart.showCurvePoint(event.target, event)) {
      event.target.closest('[data-curve-point]').focus();
      return;
    }
    const button = event.target.closest('button[data-action]');
    if (!button || button.disabled) return;
    const {action, mode, page} = button.dataset;
    if (action === 'curve-mode') modes.chart = mode;
    else if (action === 'curve-page') pages.chart = Number(page);
    else return;
    render();
    viewer.querySelector(action === 'curve-mode' ? '[aria-pressed="true"]' : '[data-curve-point]')?.focus();
  });
  document.getElementById('sharing').textContent =
    (data.legacy ? t('curveLegacySource') + ' ' : '') + t('curveSharedData');
  render();
})();
