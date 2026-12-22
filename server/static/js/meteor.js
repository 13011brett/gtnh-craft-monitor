// The Meteors tab (gcm/meteor.py): what the meteor controller is doing,
// each meteor type's stock and why it is or isn't summoning, and the
// config the controller runs, edited here. Operators change it and send
// commands; everyone else reads.

import { isOperator } from './auth.js';
import { showToast } from './craft-actions.js';
import { delegateActions, escapeHtml, formatDuration, formatQty, formatRelativeTime, onBackdropClick, pollFetch, updateHtml } from './util.js';

const COLORS = ['white', 'orange', 'magenta', 'light blue', 'yellow', 'lime', 'pink', 'gray',
  'light gray', 'cyan', 'purple', 'blue', 'brown', 'green', 'red', 'black'];

const STATE_TEXT = {
  IDLE: 'Idle', REQUESTED: 'Summoned', MINING: 'Mining', COOLDOWN: 'Cooldown',
  STUCK: 'Stuck', SETTLE: 'Settling',
};

const ACTION_TEXT = {
  pause: 'Pause', resume: 'Resume', clear_stuck: 'Clear stuck', summon: 'Summon',
  cancel_summon: 'Cancel summon', reload: 'Reload', save_stats: 'Save stats',
  use_local_config: 'Use meteor.cfg',
};

// Each editable field: [key, label, kind, help]. kind: text, list,
// int, num, bool, color, kind.
const TYPE_FORM = [
  ['name', 'Name', 'text', 'Shown here and on the computer; must be unique.'],
  ['meteor', 'Meteor', 'text', 'The Blood Magic meteor it summons (its config file name).'],
  ['kind', 'Kind', 'kind', 'Product: keeps a dust stocked. Filler: only once every product is stocked. Every: one meteor after every N rounds.'],
  ['focus', 'Focus item', 'text', 'The item the ritual eats, by its NEI name. Crafted on main when none is in stock.'],
  ['cost', 'LP cost', 'int', 'LP the meteor takes.'],
  ['color', 'Bus colour', 'color', 'Bundled colour of its own export bus (colour mode only).'],
  ['dust', 'Product dust', 'text', 'Finished product to keep stocked (product types).'],
  ['target', 'Target', 'int', 'How much dust (plus queued ore) to keep.'],
  ['ore', 'Ore materials', 'list', 'Materials whose raw ore is this product\'s buffer, comma separated.'],
  ['site', 'Site materials', 'list', 'Ores this meteor drops that nothing else brings: they tell landing and mined out apart. Empty = the ore list.'],
  ['every', 'Every N rounds', 'int', 'Every types: one meteor after this many full rounds.'],
  ['minGap', 'Min gap (s)', 'int', 'Shortest time between two of these meteors. Empty = the global setting.'],
  ['danger', 'Danger share', 'num', 'Below this share of target it jumps the queue (0-1). Empty = global.'],
  ['bufferMin', 'Buffer min', 'int', 'Raw ore below which it may summon (before it has learned the use rate).'],
  ['bufferMax', 'Buffer max', 'int', 'Most site ore to have queued; won\'t summon past it. Empty = no limit.'],
  ['dustPerOre', 'Dust per ore', 'num', 'Starting guess until it learns the real ratio.'],
  ['lockDustPerOre', 'Lock dust per ore', 'bool', 'Keep the ratio above instead of learning it.'],
  ['idle', 'Mined out after (s)', 'int', 'Seconds with no ore before the run ends and the bores stop. Raise it for big meteors that pause between bursts. Empty = learned from past runs.'],
  ['mineMax', 'Mining limit (s)', 'int', 'End a run this long after landing regardless. Empty = global.'],
  ['minInflow', 'Min inflow', 'int', 'Ore per read below this doesn\'t keep the run going. Empty = global.'],
  ['lazy', 'Keep cycling when stocked', 'bool', 'Off: a hard limit. It stops at its target even while the others keep cycling (a filler with this off never runs).'],
];

// Type switches that are on when a type doesn't say (the server's TYPE_DEFAULTS).
const TYPE_BOOL_DEFAULTS = { lazy: true };

const SETTINGS_FORM = [
  ['lpMargin', 'LP margin', 'int', 'LP kept in reserve on top of a meteor\'s cost.'],
  ['minGap', 'Min gap (s)', 'int', 'Shortest time between two meteors of one type, for types without their own.'],
  ['cooldown', 'Cooldown (s)', 'int', 'After a meteor is mined out, before the next summon.'],
  ['danger', 'Danger share', 'num', 'A type below this share of its target jumps the round robin.'],
  ['lazy', 'Keep cycling when stocked', 'bool', 'Once every type is at target, keep summoning round robin.'],
  ['requireLP', 'Require LP reading', 'bool', 'Refuse to summon if the bound orb can\'t be read.'],
  ['cpuLists', 'Loose CPU check', 'bool', 'Also count a CPU that only lists the focus as being made.'],
  ['boreDelay', 'Bore delay (s)', 'int', 'After landing, before the bores start.'],
  ['requestTimeout', 'Landing timeout (s)', 'int', 'Waiting for the LP drop after a pulse before STUCK.'],
  ['noOreTimeout', 'No-ore timeout (s)', 'int', 'After landing with no ore at all, give up on that meteor.'],
  ['mineMax', 'Mining limit (s)', 'int', 'End a run this long after landing regardless.'],
  ['minInflow', 'Min inflow', 'int', 'Ore per read below this is a trickle from elsewhere.'],
  ['calibrationRuns', 'Calibration runs', 'int', 'Meteors before learned timings replace the defaults.'],
  ['poll', 'Poll (s)', 'num', 'Seconds between reads.'],
  ['fastPoll', 'Fast poll (s)', 'num', 'Seconds between ore samples while a meteor is in play.'],
  ['pulse', 'Pulse (s)', 'num', 'How long the bus colour stays on.'],
];

let data = null;
let editing = null;      // {index} of the type in the editor; index -1 = a new one
let settingsOpen = false;
let showOff = false;     // switched-off types listed (there can be dozens: every meteor in the pack)

function config() {
  return data && data.config ? data.config.config : null;
}

function colorName(n) {
  return n == null ? '' : `${n} ${COLORS[n] || ''}`;
}

export async function fetchMeteors() {
  try {
    const res = await pollFetch('/api/meteor');
    if (!res.ok) return;
    data = await res.json();
    render();
  } catch (e) {
    // the next poll tries again
  }
}

function button(action, label, attrs = '', cls = 'range-btn') {
  return `<button class="${cls}" data-action="${action}" ${attrs}>${escapeHtml(label)}</button>`;
}

function renderStatus() {
  const s = data.status;
  const op = isOperator();
  if (!s) {
    return `<div class="connect-note"><span>No report from the meteor computer yet. It needs an Internet Card and
      <code>/home/meteor-web.cfg</code> (see the gtnh-meteor-oc README).</span></div>`;
  }
  const stateText = STATE_TEXT[s.state] || s.state || '?';
  const stale = !data.online;
  const lp = s.lp == null ? '?' : formatQty(s.lp);
  const lines = [
    `<div class="meteor-state meteor-state-${escapeHtml((s.state || '').toLowerCase())}${stale ? ' meteor-offline' : ''}">
       ${escapeHtml(stale ? 'Offline' : stateText)}${s.paused ? ' &middot; paused' : ''}${s.dry ? ' &middot; dry run' : ''}
     </div>`,
    `<div class="meteor-msg">${escapeHtml(s.msg || '')}</div>`,
    `<div class="sub">LP ${lp}${s.lp_rate ? ` (+${formatQty(s.lp_rate)}/s)` : ''} &middot; ritual: ${escapeHtml(s.ritual || '?')}
       &middot; bores ${s.bores ? 'running' : 'held'} &middot; last report ${formatRelativeTime(s.received_at)}
       ${s.mem_free != null ? `&middot; ${Math.round(s.mem_free / 1024)}k free` : ''}</div>`,
  ];
  if (s.bus && s.bus.mode === 'single') {
    lines.push(`<div class="sub">Single export bus: ${s.bus.ok ? `found (side ${s.bus.side})` : escapeHtml(s.bus.error || 'not found')}</div>`);
  }
  if (s.error) lines.push(`<div class="modal-error">${escapeHtml(s.error)}</div>`);
  if (s.seed_error) lines.push(`<div class="modal-error">Couldn't take the computer's config: ${escapeHtml(s.seed_error)}</div>`);
  const rev = data.config ? data.config.rev : null;
  if (rev != null && s.rev !== rev) {
    lines.push(`<div class="sub stale-warning">Config revision ${rev} is waiting to apply
      (the computer runs ${s.rev || 'meteor.cfg'}; it switches when no meteor is in flight).</div>`);
  }
  if (s.forced) lines.push(`<div class="sub">Next summon: ${escapeHtml(s.forced)} (requested here)</div>`);
  if (op) {
    const btns = [
      s.paused ? button('meteor-cmd', 'Resume', 'data-cmd="resume"') : button('meteor-cmd', 'Pause', 'data-cmd="pause"'),
      s.state === 'STUCK' ? button('meteor-cmd', 'Clear stuck', 'data-cmd="clear_stuck"') : '',
      s.forced ? button('meteor-cmd', 'Cancel summon', 'data-cmd="cancel_summon"') : '',
      button('meteor-settings', 'Settings…'),
      button('meteor-add-type', 'Add type…'),
    ];
    lines.push(`<div class="range-buttons meteor-buttons">${btns.join('')}</div>`);
  }
  return lines.join('');
}

function fillBar(fill) {
  if (fill == null) return '';
  const pct = Math.max(0, Math.min(100, fill * 100));
  return `<span class="meteor-bar"><span class="meteor-bar-fill" data-pct="${pct.toFixed(1)}"></span></span>`;
}

function renderTypes() {
  const cfg = config();
  const live = new Map((data.status?.types || []).map(t => [t.name, t]));
  const types = cfg ? cfg.types : (data.status?.types || []).map(t => ({ name: t.name, kind: t.kind }));
  if (!types.length) return '<div class="empty">No meteor types yet.</div>';
  const op = isOperator() && cfg;
  const single = cfg && cfg.bus && cfg.bus.mode === 'single';
  const offCount = types.filter(t => t.enabled === false).length;
  const rows = types.map((t, i) => {
    const l = live.get(t.name) || {};
    const current = data.status && data.status.current === t.name;
    const off = t.enabled === false;
    if (off && !showOff) return '';
    let stock;
    if (t.kind === 'filler') stock = 'filler (once all products are stocked)';
    else if (t.kind === 'every') stock = `every ${t.every} rounds${l.every_left != null ? ` &middot; ${Math.max(0, l.every_left)} to go` : ''}`;
    else stock = `${formatQty(l.dust)} dust + ${formatQty(l.ore)} ore &rarr; ${formatQty(l.eff)} / ${formatQty(t.target)} ${fillBar(l.fill)}`;
    const meta = [
      `${escapeHtml(t.meteor || '')}`,
      `${formatQty(t.cost)} LP`,
      `focus ${escapeHtml(t.focus || '?')}${l.focus != null ? ` (${formatQty(l.focus)} in stock)` : ''}`,
      single ? '' : `colour ${escapeHtml(colorName(t.color))}`,
      l.runs != null ? `${l.runs} meteors${l.calibrated ? '' : ' (calibrating)'}` : '',
      l.yield != null ? `~${formatQty(l.yield)} ore each` : '',
      l.last_summon_ago != null ? `last ${formatDuration(l.last_summon_ago)} ago` : '',
      l.gap_left ? `gap ${formatDuration(l.gap_left)} left` : '',
    ].filter(Boolean).join(' &middot; ');
    const btns = op ? [
      button('meteor-toggle', off ? 'Turn on' : 'Turn off', `data-index="${i}"`),
      off ? '' : button('meteor-summon', 'Summon next', `data-type="${escapeHtml(t.name)}"`),
      button('meteor-edit', 'Edit…', `data-index="${i}"`),
      i > 0 ? button('meteor-move', '↑', `data-index="${i}" data-dir="-1" title="Move up"`) : '',
      i < types.length - 1 ? button('meteor-move', '↓', `data-index="${i}" data-dir="1" title="Move down"`) : '',
    ].join('') : '';
    return `<div class="meteor-type${off ? ' meteor-type-off' : ''}${current ? ' meteor-type-current' : ''}" data-id="${escapeHtml(t.name)}">
      <div class="meteor-type-head"><span class="meteor-type-name">${escapeHtml(t.name)}</span>
        <span class="meteor-type-stock">${off ? 'off' : stock}</span></div>
      <div class="meteor-type-why">${escapeHtml(l.why || (off ? 'switched off' : ''))}${l.focus_msg ? ` &middot; ${escapeHtml(l.focus_msg)}` : ''}</div>
      <div class="sub meteor-type-meta">${meta}</div>
      ${btns ? `<div class="range-buttons meteor-buttons">${btns}</div>` : ''}
    </div>`;
  });
  const toggle = offCount
    ? `<div class="range-buttons meteor-buttons">${button('meteor-show-off',
      showOff ? `Hide the ${offCount} switched-off types` : `Show ${offCount} switched-off types`)}</div>`
    : '';
  return rows.join('') + toggle;
}

function renderLog() {
  const cmds = (data.commands || []).slice(0, 8).map(c => {
    const what = ACTION_TEXT[c.action] + (c.type ? ` ${c.type}` : '');
    const state = c.done_at ? (c.ok ? 'done' : 'failed') : (c.sent_at ? 'sent' : 'queued');
    return `<div class="meteor-log-line" data-id="cmd-${c.id}"><span class="meteor-log-when">${formatRelativeTime(c.queued_at)}</span>
      ${escapeHtml(what)} by ${escapeHtml(c.by)}: <b>${state}</b>${c.message ? ` &middot; ${escapeHtml(c.message)}` : ''}</div>`;
  });
  const events = (data.events || []).slice(0, 40).map((e, k) =>
    `<div class="meteor-log-line" data-id="ev-${e.at}-${k}"><span class="meteor-log-when">${formatRelativeTime(e.at)}</span>${escapeHtml(e.text)}</div>`);
  const by = data.config ? `Config revision ${data.config.rev}, by ${escapeHtml(data.config.updated_by)} ${formatRelativeTime(data.config.updated_at)}.` : 'No config on the site yet: the computer seeds it on its first report.';
  return `${cmds.length ? `<h3>Commands</h3>${cmds.join('')}` : ''}<h3>Log</h3>${events.join('') || '<div class="empty">Nothing yet.</div>'}
    <div class="sub">${by}</div>`;
}

function render() {
  if (!data) return;
  updateHtml(document.getElementById('meteorStatus'), renderStatus());
  updateHtml(document.getElementById('meteorTypes'), renderTypes());
  updateHtml(document.getElementById('meteorLog'), renderLog());
  for (const el of document.querySelectorAll('#meteorTypes .meteor-bar-fill')) {
    el.style.width = el.dataset.pct + '%';
  }
}

// ---------------------------------------------------------------- changes

async function send(method, url, body) {
  try {
    const res = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const json = await res.json().catch(() => ({}));
    if (!res.ok) return json.error || `HTTP ${res.status}`;
    return null;
  } catch (e) {
    return 'Could not reach server.';
  }
}

async function saveConfig(cfg) {
  const error = await send('PUT', '/api/meteor/config', { config: cfg, base_rev: data.config ? data.config.rev : null });
  if (error) {
    showToast(error, true);
    return error;
  }
  await fetchMeteors();
  return null;
}

async function command(action, type) {
  const error = await send('POST', '/api/meteor/command', { action, type });
  showToast(error || `${ACTION_TEXT[action]}${type ? ' ' + type : ''} sent to the meteor computer`, Boolean(error));
  fetchMeteors();
}

function copyConfig() {
  return JSON.parse(JSON.stringify(config()));
}

function fieldHtml(prefix, [key, label, kind, help], value) {
  const id = `${prefix}-${key}`;
  let input;
  if (kind === 'bool' && prefix === 'meteorSet') {
    // A setting left out runs meteor.lua's own default, so it has three states.
    const opts = [['', 'Computer default'], ['1', 'On'], ['0', 'Off']];
    const cur = value == null ? '' : (value ? '1' : '0');
    input = `<select id="${id}">${opts.map(([v, t]) => `<option value="${v}" ${cur === v ? 'selected' : ''}>${t}</option>`).join('')}</select>`;
  } else if (kind === 'bool') {
    const on = value == null ? Boolean(TYPE_BOOL_DEFAULTS[key]) : value;
    input = `<input type="checkbox" id="${id}" ${on ? 'checked' : ''}>`;
  } else if (kind === 'color') {
    input = `<select id="${id}">${COLORS.map((c, n) => `<option value="${n}" ${value === n ? 'selected' : ''}>${n} ${c}</option>`).join('')}</select>`;
  } else if (kind === 'kind') {
    const opts = [['', 'Product'], ['filler', 'Filler'], ['every', 'Every N rounds']];
    input = `<select id="${id}">${opts.map(([v, t]) => `<option value="${v}" ${(value || '') === v ? 'selected' : ''}>${t}</option>`).join('')}</select>`;
  } else {
    const text = value == null ? '' : (Array.isArray(value) ? value.join(', ') : String(value));
    const placeholder = prefix === 'meteorSet' ? 'computer default' : (kind === 'int' || kind === 'num' ? 'none' : '');
    input = `<input type="text" id="${id}" class="modal-amount-input meteor-input" value="${escapeHtml(text)}" placeholder="${placeholder}" spellcheck="false" autocomplete="off">`;
  }
  return `<label class="meteor-field" for="${id}"><span class="meteor-field-label">${escapeHtml(label)}</span>${input}
    <span class="meteor-field-help">${escapeHtml(help)}</span></label>`;
}

function readField(prefix, [key, , kind]) {
  const el = document.getElementById(`${prefix}-${key}`);
  if (kind === 'bool' && el.tagName === 'SELECT') return el.value === '' ? null : el.value === '1';
  if (kind === 'bool') return el.checked;
  if (kind === 'color') return Number(el.value);
  if (kind === 'kind') return el.value || null;
  const text = el.value.trim();
  if (kind === 'list') return text ? text.split(',').map(s => s.trim()).filter(Boolean) : [];
  if (kind === 'int' || kind === 'num') {
    if (!text) return null;
    const n = Number(text.replace(/_/g, ''));
    return Number.isFinite(n) ? n : text;  // the server says what's wrong with text
  }
  return text || null;
}

function openEditor(index) {
  const cfg = config();
  if (!cfg) return;
  editing = { index };
  const t = index >= 0 ? cfg.types[index] : { enabled: true, kind: null, color: firstFreeColor(cfg), ore: [], site: [] };
  document.getElementById('meteorEditTitle').textContent = index >= 0 ? `Edit ${t.name}` : 'New meteor type';
  document.getElementById('meteorEditFields').innerHTML = TYPE_FORM.map(f => fieldHtml('meteorType', f, t[f[0]])).join('');
  document.getElementById('meteorEditDelete').hidden = index < 0;
  document.getElementById('meteorEditError').style.display = 'none';
  document.getElementById('meteorEditModal').style.display = '';
}

function firstFreeColor(cfg) {
  const used = new Set(cfg.types.map(t => t.color));
  for (let c = 0; c < 16; c++) if (!used.has(c)) return c;
  return 0;
}

function closeEditor() {
  editing = null;
  document.getElementById('meteorEditModal').style.display = 'none';
}

function showEditError(id, error) {
  const el = document.getElementById(id);
  el.textContent = error;
  el.style.display = '';
}

async function submitEditor() {
  if (!editing) return;
  const cfg = copyConfig();
  const old = editing.index >= 0 ? cfg.types[editing.index] : { enabled: true };
  const t = { ...old };
  for (const f of TYPE_FORM) t[f[0]] = readField('meteorType', f);
  if (editing.index >= 0) cfg.types[editing.index] = t;
  else cfg.types.push(t);
  const error = await saveConfig(cfg);
  if (error) showEditError('meteorEditError', error);
  else closeEditor();
}

async function deleteType() {
  if (!editing || editing.index < 0) return;
  const cfg = copyConfig();
  const [gone] = cfg.types.splice(editing.index, 1);
  if (!confirm(`Delete the meteor type ${gone.name}? Its learned stats stay on the computer.`)) return;
  const error = await saveConfig(cfg);
  if (error) showEditError('meteorEditError', error);
  else closeEditor();
}

function openSettings() {
  const cfg = config();
  if (!cfg) return;
  settingsOpen = true;
  const bus = cfg.bus || { mode: 'colors', color: 0 };
  const busFields = `
    <label class="meteor-field" for="meteorBusMode"><span class="meteor-field-label">Export buses</span>
      <select id="meteorBusMode">
        <option value="colors" ${bus.mode === 'colors' ? 'selected' : ''}>One per type (each on its own colour)</option>
        <option value="single" ${bus.mode === 'single' ? 'selected' : ''}>One shared bus (filter set per summon)</option>
      </select>
      <span class="meteor-field-help">One shared bus needs an Adapter touching the export bus's cable block.</span></label>
    ${fieldHtml('meteorBus', ['color', 'Shared bus colour', 'color', 'Bundled colour of the shared bus\'s redstone line.'], bus.color)}`;
  document.getElementById('meteorSettingsFields').innerHTML = busFields +
    SETTINGS_FORM.map(f => fieldHtml('meteorSet', f, cfg.settings[f[0]])).join('');
  document.getElementById('meteorSettingsError').style.display = 'none';
  document.getElementById('meteorSettingsModal').style.display = '';
}

function closeSettings() {
  settingsOpen = false;
  document.getElementById('meteorSettingsModal').style.display = 'none';
}

async function submitSettings() {
  if (!settingsOpen) return;
  const cfg = copyConfig();
  const settings = {};
  for (const f of SETTINGS_FORM) {
    const v = readField('meteorSet', f);
    if (v !== null) settings[f[0]] = v;
  }
  cfg.settings = settings;
  cfg.bus = { mode: document.getElementById('meteorBusMode').value, color: Number(document.getElementById('meteorBus-color').value) };
  const error = await saveConfig(cfg);
  if (error) showEditError('meteorSettingsError', error);
  else closeSettings();
}

export function setupMeteorActions() {
  delegateActions(document, {
    'meteor-cmd': (el) => {
      if (el.dataset.cmd === 'use_local_config' &&
          !confirm('Drop the site\'s meteor config? The computer goes back to its meteor.cfg, which then seeds the site again.')) return;
      command(el.dataset.cmd);
    },
    'meteor-summon': (el) => command('summon', el.dataset.type),
    'meteor-toggle': async (el) => {
      const cfg = copyConfig();
      const t = cfg.types[Number(el.dataset.index)];
      t.enabled = t.enabled === false;
      await saveConfig(cfg);
    },
    'meteor-move': async (el) => {
      const cfg = copyConfig();
      const i = Number(el.dataset.index);
      const j = i + Number(el.dataset.dir);
      [cfg.types[i], cfg.types[j]] = [cfg.types[j], cfg.types[i]];
      await saveConfig(cfg);
    },
    'meteor-edit': (el) => openEditor(Number(el.dataset.index)),
    'meteor-add-type': () => openEditor(-1),
    'meteor-show-off': () => { showOff = !showOff; render(); },
    'meteor-edit-close': closeEditor,
    'meteor-edit-submit': submitEditor,
    'meteor-edit-delete': deleteType,
    'meteor-settings': openSettings,
    'meteor-settings-close': closeSettings,
    'meteor-settings-submit': submitSettings,
  });
  onBackdropClick('meteorEditModal', closeEditor);
  onBackdropClick('meteorSettingsModal', closeSettings);
}
