/* Local preset files use the same fields as user-selected inputs. */
'use strict';
window.NewPatMarkerPanels = ({state, referenceForm, assemblyLabel, activeMarkers, callerRuns, basename,
                              t, esc, select, button, notice}) => {
 const forms = new WeakMap();
 const inherited = new WeakMap();
 const cutoffModes = new WeakMap();
 // Browse can select a file from the bundled directory. Its path identifies
 // the data, not whether the user wants it to follow future preset changes.
 const explicitFiles = new WeakMap();
 const isExplicit = (target, key) => explicitFiles.get(target)?.has(key);
 function setExplicit(target, key, enabled) {
  if (enabled) {
   if (!explicitFiles.has(target)) explicitFiles.set(target, new Set());
   explicitFiles.get(target).add(key);
  } else explicitFiles.get(target)?.delete(key);
 }
 function chooseFile(target, key, path) {
  target[key] = path;
  setExplicit(target, key, Boolean(path));
 }
 function rememberSource(draft) {
  for (const [marker, resources] of Object.entries(draft.resources)) {
   // The archived paths do not say how the optional panels were selected.
   // Preserve the saved selection until the operator explicitly restores a preset.
   for (const key of ['cpin_panel','contamination_panel']) {
    if (resources[key]) setExplicit(resources, key, true);
   }
   if (resources.cpi_cutoffs) {
    cutoffModes.set(resources, {tables:!callerRuns(marker)});
    for (const item of resources.cpi_cutoffs) setExplicit(item, 'path', true);
   }
  }
  if ((draft.calling_run || draft.calling_source) && draft.custom_panel_assembly) {
   inherited.set(draft, draft.custom_panel_assembly);
  }
 }
 const catalog = () => state.boot?.marker_panels || [];
 const bundled = path => path && catalog().find(row => row.path === path);
 const namedReference = () => {
  const build = inherited.get(state.draft) || (state.draft.caller === 'tables' ? '' : referenceForm('new').build);
  return ['grch37', 'grch38'].includes(build) ? build : '';
 };
 function form() {
  const draft = state.draft;
  if (!forms.has(draft)) {
   const saved = {build: namedReference(), cutoffs: {}};
   for (const [marker, resources] of Object.entries(draft.resources)) {
    const entry = [resources.panel, resources.cpin_panel, resources.contamination_panel,
                   ...(resources.cpi_cutoffs || []).map(item => item.path), resources.popfreq].map(bundled).find(Boolean);
    if (entry) {
     saved.build ||= entry.build;
     // An archived frequency file alone is not a site selection. Leave the
     // matching cutoff selectable even when it has the same numeric value.
     if (entry.role !== 'frequencies') saved.cutoffs[marker] = entry.cutoff;
    }
   }
   forms.set(draft, saved);
  }
  return forms.get(draft);
 }
 function preset(marker, role) {
  const {build, cutoffs} = form(), cutoff = cutoffs[marker];
  if (!build || (!cutoff && role !== 'x' && role !== 'y')) return;
  const type = role === 'y' ? 'SNP' : marker;
  return catalog().find(row => row.build === build && row.marker === type && row.role === role &&
                               (!row.cutoff || row.cutoff === cutoff));
 }
 function assign(target, key, entry) {
  if (isExplicit(target, key)) return;
  // A file explicitly cleared by the user stays empty. An explicit restore is
  // available for each individual slot, without losing the other overrides.
  if (entry && (target[key] === undefined || target[key] === '' || bundled(target[key]))) {
   target[key] = entry.path;
  } else if (!entry && bundled(target[key])) {
   delete target[key];
  }
 }
 // Each marker may use a caller or imported tables, even in a mixed draft.
 // Keep the inactive selection out of the submitted plan. On the first switch,
 // carry compatible rows across without letting later edits mutate both lists.
 function syncCutoffs(res, tables, auto, manual) {
  const mode = cutoffModes.get(res);
  if (!mode) {
   cutoffModes.set(res, {tables});
  } else if (mode.tables !== tables) {
   const leaving = res.cpi_cutoffs;
   if (Object.hasOwn(mode, 'inactive')) {
    if (mode.inactive === undefined) delete res.cpi_cutoffs;
    else res.cpi_cutoffs = mode.inactive;
   } else if (leaving) {
    res.cpi_cutoffs = leaving.map(item => {
     const copy = {...item};
     setExplicit(copy, 'path', isExplicit(item, 'path'));
     return copy;
    });
   }
   cutoffModes.set(res, {tables, inactive:leaving});
  }
  const cutoffs = res.cpi_cutoffs;
  if (!cutoffs && tables && auto) res.cpi_cutoffs = [{label:'Cutoff_' + auto.cutoff, path:auto.path}];
  if (!cutoffs?.length) return;
  res.cpi_cutoffs = cutoffs.flatMap(item => {
   const previous = bundled(item.path);
   // Browsing to a bundled file does not itself select a preset.
   if (!previous || manual || isExplicit(item, 'path')) return [item];
   if (!auto) return [];
   const label = item.label === 'Cutoff_' + previous.cutoff ? 'Cutoff_' + auto.cutoff : item.label;
   return [{label, path:auto.path}];
  });
  if (!res.cpi_cutoffs.length) delete res.cpi_cutoffs;
 }
 function sync() {
  if (!catalog().length) return;
  const draft = state.draft, info = form();
  info.build = namedReference() || info.build;
  for (const marker of ['DNP','SNP']) {
   const res = draft.resources[marker], auto = preset(marker, 'autosomes');
   const tables = !callerRuns(marker);
   assign(res, 'panel', tables ? null : auto);
   // A custom calling panel needs its own frequencies. Never silently pair it
   // with the frequency table of an earlier autosomal selection.
   const custom = !tables && !bundled(res.panel);
   const manual = info.cutoffs[marker] === undefined;
   const standalone = (tables || res.panel === undefined) && manual && bundled(res.popfreq)?.build === info.build;
   if (!standalone) assign(res, 'popfreq', custom ? null : preset(marker, 'frequencies'));
   assign(res, 'contamination_panel', tables ? auto : null);
   assign(res, 'cpin_panel', tables ? auto : null);
   syncCutoffs(res, tables, auto, manual);
  }
  const panels = draft.fetal_sex?.panels;
  if (panels) {
   for (const role of ['x','y']) {
    const apply = info.cutoffs[panels.autosomes] || bundled(panels[role].path);
    const expected = apply && preset(panels.autosomes, role);
    assign(panels[role], 'path', expected?.marker === panels[role].marker ? expected : null);
    if (panels[role].path === undefined) panels[role].path = '';
   }
  }
  if (draft.dnp_frequency_acknowledgement !== bundled(draft.resources.DNP.popfreq)?.sha256) {
   delete draft.dnp_frequency_acknowledgement;
  }
 }
 function usesCustomAssembly() {
  const draft = state.draft, panels = draft.fetal_sex?.panels;
  // Linked counts keep their declaration even after the last custom list is replaced.
  if ((draft.calling_run || draft.calling_source) && draft.custom_panel_assembly) return true;
  const custom = path => path && !bundled(path);
  return custom(panels?.x?.path) || custom(panels?.y?.path) || activeMarkers().some(marker => {
   const files = draft.resources[marker], modules = draft.branches[marker];
   return callerRuns(marker) && custom(files.panel) ||
          modules.includes('contamination') && custom(files.contamination_panel) ||
          modules.includes('cpin') && custom(files.cpin_panel) ||
          (modules.includes('cpi') || modules.includes('cpin')) && custom(files.popfreq) ||
          modules.includes('cpi') && files.cpi_cutoffs?.some(row => custom(row.path));
  });
 }
 function tablePanelBuild() {
  const draft = state.draft;
  for (const marker of activeMarkers()) {
   const files = draft.resources[marker], modules = draft.branches[marker];
   const selected = [];
   if (modules.includes('contamination')) selected.push(files.contamination_panel);
   if (modules.includes('cpi') || modules.includes('cpin')) selected.push(files.popfreq);
   if (modules.includes('cpin')) selected.push(files.cpin_panel);
   if (modules.includes('cpi')) selected.push(...(files.cpi_cutoffs || []).map(row => row.path));
   const entry = selected.map(bundled).find(Boolean);
   if (entry) return entry.build;
  }
  return draft.custom_panel_assembly;
 }
 function assemblyChange(preview = state.preview) {
  const previous = state.draft.calling_source?.previous_panel_assembly;
  if (!previous) return '';
  // A custom list can be recognized by the backend only during validation.
  const current = preview?.detected_panel_assembly || tablePanelBuild();
  return current && current !== previous ? t('panelAssemblyChanged')
   .replace('{previous}', assemblyLabel(previous)).replaceAll('{current}', assemblyLabel(current)) : '';
 }
 function assemblyHint() {
  const previous = state.draft.calling_source?.previous_panel_assembly;
  if (!previous) {
   return state.draft.calling_source || state.draft.calling_run ? notice(t('unknownCountAssembly'), 'warning') : '';
  }
  const change = assemblyChange();
  if (change) return notice(change, 'warning');
  return '<p class="help">' + esc(t('previousPanelAssembly').replace('{previous}', assemblyLabel(previous))) + '</p>';
 }
 function customAssembly(review = false) {
  const original = inherited.get(state.draft);
  if (original) return '<p>' + esc(t('callingAssembly') + ' · ' + assemblyLabel(original)) + '</p>';
  const hint = assemblyHint();
  const declared = state.draft.custom_panel_assembly || '';
  if (!usesCustomAssembly()) return hint;
  const label = t('customPanelAssembly'), fixed = namedReference();
  const options = [['',t('assemblyUnspecified')], ...['grch37','grch38'].map(id => [id,assemblyLabel(id)])];
  const summary = label + ' · ' + (declared ? assemblyLabel(declared) : t('assemblyUnspecified'));
  const field = review ? '<p>' + esc(summary) + '</p>' :
   select(label,'custom-panel-assembly',options,declared,'data-panel-choice="custom"');
  if (declared && fixed && declared !== fixed) return hint + field + notice(t('customAssemblyConflict'),'error');
  return hint + field + (review && declared ? '' : '<p class="help">' + esc(t('customAssemblyHelp')) + '</p>');
 }
 // Only flag known conflicts. Custom frequencies can cover multiple cutoffs.
 // Confirmation keeps the selected files in place. The plan must still validate.
 function presetConflicts(key, value) {
  if (!value || !['build','DNP','SNP'].includes(key)) return [];
  const conflicts = new Set(), draft = state.draft;
  for (const marker of activeMarkers()) {
   if (key !== 'build' && key !== marker) continue;
   const res = draft.resources[marker], modules = draft.branches[marker];
   const paired = modules.some(m => m === 'cpi' || m === 'cpin') &&
     (res.popfreq === undefined || bundled(res.popfreq));
   const inspect = (target, field, checkCutoff) => {
    const entry = isExplicit(target, field) && bundled(target[field]);
    if (entry && (key === 'build' ? entry.build !== value :
       checkCutoff && paired && entry.cutoff !== value)) conflicts.add(entry.path);
   };
   if (callerRuns(marker)) inspect(res, 'panel', true);
   if (paired) inspect(res, 'popfreq', true);
   if (modules.includes('contamination')) inspect(res, 'contamination_panel', false);
   if (modules.includes('cpin')) inspect(res, 'cpin_panel', true);
   if (modules.includes('cpi')) for (const item of res.cpi_cutoffs || []) inspect(item, 'path', true);
  }
  return [...conflicts];
 }
 function change(key, value) {
  if (inherited.has(state.draft) && (key === 'custom' || key === 'build')) return;
  if (key === 'custom') {
   if (value) state.draft.custom_panel_assembly = value;
   else delete state.draft.custom_panel_assembly;
   return;
  }
  if (key === 'acknowledge') {
   const row = bundled(state.draft.resources.DNP.popfreq);
   if (value && row?.frequency_warnings) state.draft.dnp_frequency_acknowledgement = row.sha256;
   else delete state.draft.dnp_frequency_acknowledgement;
   return;
  }
  const info = form();
  if (key === 'build') info.build = value;
  else info.cutoffs[key] = value;
  sync();
 }
 function picker() {
  const markers = activeMarkers();
  if (!catalog().length || !markers.length) return '';
  const info = form(), fixed = namedReference();
  const build = fixed || info.build;
  const options = [['',t('customMarkerFiles')], ...['grch37','grch38'].map(id => [id,assemblyLabel(id)])];
  const fields = fixed ? '' : select(t('panelAssembly'), 'panel-assembly', options, build, 'data-panel-choice="build"');
  const controls = build ? markers.map(marker => {
   const presets = catalog().filter(row => row.build === build && row.marker === marker && row.role === 'autosomes');
   const values = [['',t('customMarkerFiles')], ...presets.map(row => [row.cutoff,
    row.cutoff + ' · ' + row.loci + ' ' + t('panelLoci')])];
   return select(t('autosomalCutoff') + ' · ' + marker, 'panel-cutoff-' + marker, values,
                 info.cutoffs[marker] || '', 'data-panel-choice="' + marker + '"');
  }).join('') : '';
  return '<fieldset class="choice-fieldset"><legend>' + esc(t('markerPresets')) +
   (fixed ? ' · ' + esc(assemblyLabel(fixed)) : '') + '</legend><div class="form-row">' +
   fields + controls + '</div><p class="help">' + esc(t('markerPresetHelp')) + '</p></fieldset>';
 }
 function hint(key, value) {
  if (!catalog().length || !/^(resource|fetal-panel|cutoff)\./.test(key)) return '';
  const entry = bundled(value);
  const description = entry ? '<small class="help">' + esc(assemblyLabel(entry.build) + ' · ' + entry.marker +
    (entry.cutoff ? ' · ' + entry.cutoff : ' · ' + entry.role.toUpperCase())) + '</small>' : '';
  const [type, field, slot] = key.split('.');
  const marker = type === 'fetal-panel' ? state.draft.fetal_sex?.panels?.autosomes : field;
  const role = type === 'fetal-panel' ? field : slot === 'popfreq' ? 'frequencies' : 'autosomes';
  const fallback = preset(marker, role);
  const res = state.draft.resources[marker];
  const target = type === 'cutoff' ? res.cpi_cutoffs[Number(slot)] :
    type === 'fetal-panel' ? state.draft.fetal_sex.panels[field] : res;
  if (!fallback || entry && !isExplicit(target, type === 'resource' ? slot : 'path')) return description;
  if (['contamination_panel','cpin_panel'].includes(slot) && callerRuns(marker)) return description;
  if (type === 'cutoff' && (callerRuns(marker) ||
     res.cpi_cutoffs.some(item => item !== target && item.path === fallback.path))) return description;
  if (slot === 'popfreq' && callerRuns(marker) && !bundled(state.draft.resources[marker].panel)) {
   return '<small class="help">' + esc(t('customPanelFrequencies')) + '</small>';
  }
  return description + button(t('restoreMarkerFile'), 'restore-marker-file', {key}, 'small quiet');
 }
 function replaceCutoff(marker, index, value, explicit = true) {
  const item = state.draft.resources[marker].cpi_cutoffs[index];
  const previous = bundled(item.path), next = bundled(value);
  const label = entry => entry ? 'Cutoff_' + entry.cutoff : 'Panel_' + (index + 1);
  if (item.label === label(previous)) item.label = label(next);
  item.path = value;
  setExplicit(item, 'path', explicit && Boolean(value));
 }
 function restore(key) {
  const [type, field, slot] = key.split('.');
  if (type === 'fetal-panel') {
   const panels = state.draft.fetal_sex.panels;
   setExplicit(panels[field], 'path', false);
   panels[field].path = preset(panels.autosomes, field)?.path || '';
  } else if (type === 'cutoff') {
   replaceCutoff(field, Number(slot), preset(field, 'autosomes').path, false);
  } else if (type === 'resource') {
   const resources = state.draft.resources[field];
   setExplicit(resources, slot, false);
   delete resources[slot];
  }
  sync();
 }
 function frequencyPath() {
  const draft = state.draft;
  if (activeMarkers().includes('DNP') && draft.branches.DNP.some(m => m === 'cpi' || m === 'cpin')) {
   return draft.resources.DNP.popfreq;
  }
 }
 function needsConfirmation() {
  const entry = bundled(frequencyPath());
  return entry?.frequency_warnings && state.draft.dnp_frequency_acknowledgement !== entry.sha256;
 }
 function warning(review = false) {
  const path = frequencyPath();
  if (!path) return '';
  const inspect = '<div class="actions section-gap">' + button(t('reviewDnpFrequencies'), 'review-frequencies') + '</div>';
  const entry = bundled(path);
  if (!entry?.frequency_warnings) return inspect;
  const checked = !needsConfirmation();
  const message = t('dnpFrequencyWarning').replace('{total}', entry.frequency_differences)
   .replace('{count}', entry.frequency_warnings);
  return notice(message, 'warning') + inspect + (review ? '' :
   '<label class="check-row"><input type="checkbox" data-panel-choice="acknowledge" ' +
   (checked ? 'checked' : '') + '><span>' + esc(t('confirmDnpFrequencies')) + '</span></label>');
 }
 function review() {
  let html = customAssembly(true) + warning(true);
  for (const marker of activeMarkers()) {
   const calling = callerRuns(marker);
   const files = state.draft.resources[marker], modules = state.draft.branches[marker];
   const line = (module, selection) => '<p class="path">' + esc(t(module) + ' · ' + marker + ' · ' +
    (selection || t('allEligibleSites'))) + '</p>';
   if (modules.includes('cpi') && (!calling || files.cpi_cutoffs?.length)) {
    const sites = (files.cpi_cutoffs || []).map(row => row.label + ' · ' + basename(row.path));
    html += line('cpi', sites.join(', '));
   }
   if (modules.includes('cpin') && (!calling || files.cpin_panel)) html += line('cpin', basename(files.cpin_panel));
  }
  return html;
 }
 return {picker, change, presetConflicts, usesCustomAssembly, customAssembly, hint, restore, replaceCutoff, sync, warning, review,
         assemblyChange, needsConfirmation, rememberSource, chooseFile};
};
