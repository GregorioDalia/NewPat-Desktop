/* The review uses decimal strings from the selected input. Never recalculate them in JS. */
'use strict';
window.NewPatFrequencyReview = ({state, rpc, submittedDraft, modal, t, esc, button, notice, humanError,
                                  assemblyLabel, currentModal, currentDraft}) => {
 const filters = {different:'frequencyDifferent', above:'frequencyAbove', outside:'frequencyOutside', all:'frequencyAll'};
 const reasons = {above:'frequencyAbove', below:'frequencyBelow', equal:'frequencyEqual'};
 function renderRow(row) {
  const marker = row.chr + ':' + row.pos1 + '–' + row.pos2;
  const flag = row.direction === 'equal' ? '' : ' class="frequency-flag"';
  const cells = [marker, row.ref, row.alt, row.sum, row.delta, t(reasons[row.direction])];
  return '<tr' + flag + '><th scope="row">' + esc(row.line) + '</th>' +
   cells.map(value => '<td>' + esc(value) + '</td>').join('') + '</tr>';
 }
 function show(page, preset) {
  const {name, mode, counts, offset, limit, rows, source_sha256:digest} = page;
  const title = [t('reviewDnpFrequencies'), preset && assemblyLabel(preset.build), name].filter(Boolean).join(' · ');
  const choices = Object.entries(filters).map(([key,label]) =>
   '<button class="button small" data-action="review-frequencies" data-mode="' + key +
   '" data-digest="' + esc(digest) + '" aria-pressed="' + (key === mode) + '">' +
   esc(t(label)) + ' · ' + esc(counts[key]) + '</button>').join('');
  const headers = [t('frequencyLine'), t('frequencyLocus'), 'Ref_f.pop', 'Alt_f.pop', t('frequencySum'),
                   t('frequencyDelta'), t('frequencyCheck')];
  const caption = t(filters[mode]) + ' · ' + (offset+1) + '–' + (offset+rows.length) + ' / ' + counts[mode];
  const table = rows.length ?
   '<div class="table-scroll" tabindex="0" role="region" aria-label="' + esc(t('reviewDnpFrequencies')) + '">' +
   '<table class="table"><caption>' + esc(caption) + '</caption><thead><tr>' +
   headers.map(label => '<th scope="col">' + esc(label) + '</th>').join('') +
   '</tr></thead><tbody>' + rows.map(renderRow).join('') + '</tbody></table></div>' :
   '<p role="status">' + esc(t('frequencyNoMatch')) + '</p>';
  const pager = (offset ? button(t('previous'), 'review-frequencies', {mode,digest,offset:offset-limit}, 'small') : '') +
   (offset + limit < counts[mode] ? button(t('next'), 'review-frequencies', {mode,digest,offset:offset+limit}, 'small') : '');
  modal(title, '<section class="frequency-review"><p>' + esc(t('frequencyReviewHelp')) + '</p>' +
        '<div class="actions">' + choices + '</div>' + table + '</section>', pager);
 }
 return async ({mode='different', offset=0, digest} = {}) => {
  const draft = submittedDraft(), revision = currentDraft();
  if (!draft.resources.DNP.popfreq) return;
  const preset = state.boot.marker_panels?.find(entry => entry.path === draft.resources.DNP.popfreq);
  const title = t('reviewDnpFrequencies');
  modal(title, '<p role="status">' + esc(t('loading')) + '</p>');
  const generation = currentModal();
  const current = () => generation === currentModal() && revision === currentDraft() && state.view === 'new';
  try {
   const page = await rpc('plan.dnp_frequencies', {draft, mode, offset:Number(offset), source_sha256:digest});
   if (!current()) return;
   if (preset && preset.sha256 !== page.source_sha256) {
    modal(title, notice(t('frequencyChangedPreset'), 'error'));
    return;
   }
   show(page, preset);
  } catch (error) {
   if (current()) modal(title, notice(humanError(error), 'error'));
  }
 };
};
