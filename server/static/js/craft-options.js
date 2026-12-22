// The two options AE2's own request screen has, in every dialog that
// requests a craft (the craft dialog, a multiblock kit's, a batch's):
// Ignore missing starts the craft even if ingredients are missing, Lite
// crafting plans it with AE2's faster, simpler calculation.
//
// As in the game, Lite is a lasting preference (per browser) and Ignore
// missing is for one request: it's off again in the next dialog. Only one
// of the dialogs is open at a time, so they share one state.

import { delegateActions, updateHtml } from './util.js';

const LITE_KEY = 'gtnhCraftMonitor.liteCrafting';

// Whether the game's OpenComputers has the options: true, false, or null
// when craft_monitor.lua hasn't said (one too old never does).
let supported = null;
let ignoreMissing = false;
let lite = false;  // read in setupCraftOptions()

const OPTIONS = [
  { id: 'ignore_missing', label: 'Ignore missing', title: 'Start the craft even if ingredients are missing' },
  { id: 'lite', label: 'Lite crafting', title: 'Plan it with AE2\'s faster, simpler calculation' },
];

// What the line under the buttons says (pure, tested under
// server/tests/js/).
export function optionsNote(support, options) {
  if (support === false) return 'These need GTNH 2.9.3 or newer (OpenComputers 1.12.72).';
  if (support !== true) return 'These need GTNH 2.9.3 or newer (OpenComputers 1.12.72), and an up-to-date craft_monitor.lua.';
  const parts = [];
  if (options.ignore_missing) parts.push('Starts even if ingredients are missing, then waits for them to reach the network.');
  if (options.lite) parts.push('Plans much faster, but with one pattern per item: no substitutions, no pattern priorities.');
  return parts.join(' ');
}

// What a craft request asks for, as the server takes it.
export function craftOptions() {
  return { ignore_missing: supported === true && ignoreMissing, lite: supported === true && lite };
}

// "ignoring missing · lite" for a request that asked for either.
export function requestOptionsText(request) {
  return [request.ignore_missing ? 'ignoring missing' : '', request.lite ? 'lite' : ''].filter(Boolean).join(' · ');
}

function render() {
  const on = craftOptions();
  const note = optionsNote(supported, on);
  const html = `<div class="range-buttons craft-options-buttons">${OPTIONS.map(o =>
    `<button type="button" class="range-btn${on[o.id] ? ' active' : ''}" data-action="craft-option" data-option="${o.id}"`
    + ` aria-pressed="${on[o.id]}" title="${o.title}"${supported === true ? '' : ' disabled'}>${o.label}</button>`).join('')}</div>`
    + (note ? `<div class="modal-note craft-options-note" data-id="note">${note}</div>` : '');
  document.querySelectorAll('[data-craft-options]').forEach(el => updateHtml(el, html));
}

// From each crafts answer (crafts.js).
export function setCraftOptionsSupport(value) {
  const next = typeof value === 'boolean' ? value : null;
  if (next === supported) return;
  supported = next;
  render();
}

// A dialog that requests a craft opened.
export function resetCraftOptions() {
  ignoreMissing = false;
  render();
}

function toggle(id) {
  if (id === 'lite') {
    lite = !lite;
    try {
      if (lite) localStorage.setItem(LITE_KEY, '1'); else localStorage.removeItem(LITE_KEY);
    } catch (e) { /* per-viewer nicety only */ }
  } else {
    ignoreMissing = !ignoreMissing;
  }
  render();
}

export function setupCraftOptions() {
  try { lite = localStorage.getItem(LITE_KEY) === '1'; } catch (e) { /* off */ }
  delegateActions(document, { 'craft-option': (el) => toggle(el.dataset.option) });
  render();
}
