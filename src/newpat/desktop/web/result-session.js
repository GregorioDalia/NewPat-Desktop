'use strict';
/* Read-only result navigation. Each window owns its requests and selection. */
window.NewPatResultSession = function createResultSession({
  state, rpc, render, rememberPage, humanError, dialogOpen, selectionLost,
}) {

  let runVersion = 0;
  let refreshVersion = 0;
  let entryVersion = 0;
  let tableVersion = 0;
  let searchTimer;

  function currentGroup() {
    return state.overview?.modules?.find(group => group.module + '|' + group.marker === state.module);
  }

  function currentEntry() {
    return currentGroup()?.entries?.[state.entry];
  }

  // Positions, translated display names and row numbers can change on refresh.
  // Family role and analysis distinguish several uses of the same sample.
  function entryKey(entry) {
    if (!entry) return null;
    const context = entry.family_context;
    return JSON.stringify([
      entry.step_id, entry.sample_id, entry.family_id, entry.native_family,
      entry.analysis, entry.cutoff, context?.module, context?.step_id, context?.id, context?.role,
      entry.file_id,
    ]);
  }

  function selection() {
    return {
      module: state.module, key: entryKey(currentEntry()),
      tableFile: state.tableFile, search: state.tableSearch, offset: state.tableOffset,
      curveModes: {...state.curveModes}, curvePages: {...state.curvePages},
    };
  }

  function cancelTable() {
    clearTimeout(searchTimer);
    ++tableVersion;
  }

  function cancelEntry() {
    ++entryVersion;
    cancelTable();
  }

  function invalidate() {
    cancelEntry();
    return ++runVersion;
  }

  function clearEntry() {
    cancelEntry();
    Object.assign(state, {
      table: null, tableFile: null, tableSearch: '', tableOffset: 0,
      curves: [], curveModes: {}, curvePages: {},
    });
  }

  function selectPrevious(previous) {
    state.module = previous.module;
    state.entry = 0;
    if (!state.module || state.module === 'files') return true;
    const group = currentGroup();
    if (group && previous.key === null) return true;
    const entries = group?.entries || [];
    const matches = entries.filter(entry => entryKey(entry) === previous.key);
    if (matches.length === 1) {
      state.entry = entries.indexOf(matches[0]);
      return true;
    }
    // Never transfer a filter or a family table to an unverified replacement.
    state.module = null;
    clearEntry();
    render();
    selectionLost();
    return false;
  }

  async function whileCurrent(request, current) {
    try {
      const result = await request;
      if (current()) return result;
    } catch (error) {
      // A failure from an abandoned request belongs to the old view too.
      if (current()) throw error;
    }
  }

  function runParams(id = state.runId, token = state.run?.run_token) {
    return token ? {run_id: id, run_token: token} : {run_id: id};
  }

  async function readRun(id, token) {
    // Keep a stable key order for refresh comparisons, regardless of transport.
    const {run, overview, files} = await rpc('runs.open', runParams(id, token));
    return {run, overview, files};
  }

  async function loadRun(id, remember = true, token = null) {
    const version = invalidate();
    const snapshot = await whileCurrent(readRun(id, token), () => version === runVersion);
    if (!snapshot) return;
    if (remember && (state.view !== 'archive' || state.runId !== id || !state.run)) rememberPage();
    clearEntry();
    Object.assign(state, snapshot, {
      runId: id, runTab: 'results', module: null, entry: 0, view: 'archive',
    });
    render();
    document.getElementById('main').focus();
    return true;
  }

  async function readTable(file, offset, query) {
    const table = await rpc('runs.table', {...runParams(), file_id: file, offset, limit: 100, query});
    return {...table, appliedQuery: query};
  }

  function renderResults() {
    const active = document.activeElement;
    const restore = !dialogOpen() && ['site-search', 'result-marker', 'result-entry'].includes(active?.id);
    const start = restore && active.selectionStart;
    const end = restore && active.selectionEnd;
    render();
    if (!restore) return;
    const next = document.getElementById(active.id);
    next?.focus({preventScroll: true});
    if (typeof start === 'number') next?.setSelectionRange?.(start, end);
  }

  async function loadEntry(previous = null, refreshing = false) {
    const entry = currentEntry();
    const group = currentGroup();
    if (!entry) {
      clearEntry();
      renderResults();
      return true;
    }

    const file = entry.site_file_id || (group.module.endsWith('-call') ? entry.file_id : null);
    const curveIds = group.module === 'cpi' ? entry.curve_file_ids || [] : [];
    const sameTable = file && previous?.tableFile === file;
    const offset = sameTable ? previous.offset : 0;
    const query = sameTable ? previous.search : '';
    // Keep the previous display intact only for a verified refresh of the same
    // selection and files. Swap the translated summary and curves together.
    const keep = refreshing && file === state.tableFile && curveIds.length === state.curves.length &&
      curveIds.every((id, i) => id === state.curves[i].file.id);
    if (keep) {
      cancelEntry();
    } else {
      clearEntry();
      Object.assign(state, {tableFile: file, tableOffset: offset, tableSearch: query});
      renderResults();
    }
    if (!file && !curveIds.length) {
      if (keep) renderResults();
      return true;
    }
    const version = entryVersion;
    const tableRequest = tableVersion;
    const curves = curveIds.map(id =>
      rpc('runs.curve', {...runParams(), file_id: id})
        .catch(error => ({file: {id}, error: humanError(error)}))
    );
    const result = await whileCurrent(Promise.all([
      file ? readTable(file, offset, query) : null, Promise.all(curves),
    ]), () => version === entryVersion && currentEntry() === entry);
    if (!result) return;

    const [table, charts] = result;
    if (tableRequest === tableVersion) state.table = table;
    state.curves = charts;
    if (previous && !keep) {
      for (const {file: chart} of charts) {
        if (previous.curveModes[chart.id]) state.curveModes[chart.id] = previous.curveModes[chart.id];
        if (previous.curvePages[chart.id]) state.curvePages[chart.id] = previous.curvePages[chart.id];
      }
    }
    renderResults();
    return true;
  }

  async function loadTable(offset = 0) {
    if (!state.tableFile) return;
    // A click on a previous result must not supersede the pending first page.
    if (offset && state.table?.appliedQuery !== state.tableSearch) return;
    cancelTable();
    const version = tableVersion;
    const {tableFile, tableSearch} = state;
    const table = await whileCurrent(readTable(tableFile, offset, tableSearch), () =>
      version === tableVersion && tableFile === state.tableFile && tableSearch === state.tableSearch
    );
    if (!table) return;
    state.table = table;
    state.tableOffset = offset;
    renderResults();
    return true;
  }

  function searchTable(query, onError) {
    cancelTable();
    state.tableSearch = query;
    // A language or job refresh can snapshot the selection before the timer fires.
    state.tableOffset = 0;
    for (const button of document.querySelectorAll('[data-action="table-page"]')) button.disabled = true;
    // Coalesce typing, but let clearing a filter restore the first page now.
    if (!query) return loadTable().catch(onError);
    searchTimer = setTimeout(() => loadTable().catch(onError), 150);
  }

  async function refreshOpenedRun({languageChanged = false} = {}) {
    const id = state.runId;
    if (state.view !== 'archive' || !state.run || !id || dialogOpen()) return;
    const request = ++refreshVersion;
    const version = languageChanged ? invalidate() : runVersion;
    const current = () => request === refreshVersion && version === runVersion &&
      state.view === 'archive' && state.runId === id && state.run && !dialogOpen();
    const snapshot = await whileCurrent(readRun(id, state.run.run_token), current);
    if (!snapshot) return;
    const {run, overview, files} = state;
    if (!languageChanged && JSON.stringify(snapshot) === JSON.stringify({run, overview, files})) return;
    const previous = selection();
    Object.assign(state, snapshot);
    if (!selectPrevious(previous)) return;
    if (state.module && state.module !== 'files') await loadEntry(previous, true);
    else render();
  }

  return {
    get version() { return runVersion; },
    get entryVersion() { return entryVersion; },
    currentGroup, currentEntry, runParams, selection, selectPrevious, invalidate, clearEntry,
    loadRun, loadEntry, loadTable, searchTable, refreshOpenedRun,
  };
};
