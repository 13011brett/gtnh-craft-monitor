// Production: how much of an item came into and went out of storage over
// a period, per second / minute / hour (/api/network/production) - in the
// item dialog - and the Production dialog on the Network tab: every item
// by how much was made, used or the net, and the items being measured
// (/api/network/production/top). Measuring an item has it read on every
// watched-items check (a minute by default) instead of only on full scans.
import { isOperator } from './auth.js';
import { showToast } from './craft-actions.js';
import { nameText } from './description.js';
import { findNetworkItem, openItemHistory } from './history.js';
import { networkItemKey } from './network.js';
import { delegateActions, escapeHtml, formatDuration, formatQty, iconClass, iconUrl, onBackdropClick } from './util.js';

const REFRESH_MS = 30000;

let panelItem = null;       // the item dialog's item
let panelPeriod = '1h';     // a period name, or 'meter': since measuring started
let panelData = null;
let panelTimer = null;

let listPeriod = '1h';
let listSort = 'made';
let listTimer = null;
let listRows = [];
let listMeters = [];

// A non-negative amount, with decimals only where they say something.
export function amountText(n) {
  if (n == null) return '?';
  const abs = Math.abs(n);
  if (abs >= 1000) return formatQty(n);
  if (abs >= 100 || abs === 0) return String(Math.round(n));
  if (abs >= 10) return n.toFixed(1);
  return String(Number(n.toPrecision(2)));  // 0.0028, not 0.00
}

// "3.40/s · 204/min · 12.2k/h" for a rate {per_second, per_minute, per_hour}.
export function rateText(rate, unit = '') {
  if (!rate) return '';
  return [['per_second', 's'], ['per_minute', 'min'], ['per_hour', 'h']]
    .map(([k, per]) => `${amountText(rate[k])}${unit}/${per}`).join(' · ');
}

function signed(n, text) {
  return (n > 0 ? '+' : n < 0 ? '−' : '') + text;
}

function unitOf(kind) {
  return kind === 'fluid' ? ' mB' : '';
}

// How often the item is read, and what that means for made/used.
export function readingText(reading) {
  if (!reading) return '';
  const every = reading.every_seconds ? `about every ${formatDuration(reading.every_seconds)}` : 'on each full scan';
  return reading.watched
    ? `Read ${every}, between full scans too.`
    : `Read only on full scans, ${every}. Measure it to read it every minute or so.`;
}

// ------------------------------------------------------------ item dialog

function panelKey() {
  const it = panelItem;
  return it ? networkItemKey(it.mod, it.internal, it.damage, it.kind, it.variant) : null;
}

export function showProductionPanel(it) {
  panelItem = it;
  panelPeriod = '1h';
  panelData = null;
  document.getElementById('productionPanel').hidden = false;
  renderPanel();
  fetchPanel();
  clearInterval(panelTimer);
  panelTimer = setInterval(() => {
    if (document.getElementById('itemHistoryModal').style.display === 'none') return;
    fetchPanel();
  }, REFRESH_MS);
}

export function hideProductionPanel() {
  panelItem = null;
  clearInterval(panelTimer);
  panelTimer = null;
  document.getElementById('productionPanel').hidden = true;
}

async function fetchPanel() {
  const key = panelKey();
  if (!key) return;
  const params = new URLSearchParams({ item: key });
  const meterStart = panelData && panelData.meter && panelData.meter.started_at;
  if (panelPeriod === 'meter' && meterStart) {
    params.set('from', String(meterStart));
  } else {
    params.set('period', panelPeriod === 'meter' ? '1h' : panelPeriod);
  }
  try {
    const res = await fetch('/api/network/production?' + params);
    const data = await res.json();
    if (key !== panelKey()) return;
    if (!res.ok) {
      // A meter started less than a minute ago has no rates yet.
      const young = panelPeriod === 'meter' && meterStart && Date.now() / 1000 - meterStart < 90;
      panelData = { ...(panelData || {}), production: null,
        error: young ? 'Measuring from now: the first numbers show after a minute or so of readings.' : data.error };
    } else {
      panelData = data;
      if (panelPeriod === 'meter' && !data.meter) panelPeriod = '1h';
    }
  } catch (e) {
    panelData = { ...(panelData || {}), error: 'Could not reach server.' };
  }
  renderPanel();
}

function statRow(label, total, rate, unit, sign) {
  const totalText = sign ? signed(total, amountText(Math.abs(total)) + unit) : amountText(total) + unit;
  const rateLine = rate
    ? (sign ? signed(rate.per_minute, rateText({
      per_second: Math.abs(rate.per_second), per_minute: Math.abs(rate.per_minute), per_hour: Math.abs(rate.per_hour),
    }, unit)) : rateText(rate, unit))
    : 'not long enough to give a rate yet';
  return `<div class="production-stat"><span class="production-stat-label">${label}</span>`
    + `<span class="production-stat-total">${escapeHtml(totalText)}</span>`
    + `<span class="production-stat-rate">${escapeHtml(rateLine)}</span></div>`;
}

function renderPanel() {
  const meter = panelData && panelData.meter;
  document.querySelectorAll('#productionPeriods .range-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.period === panelPeriod);
  });
  const meterBtn = document.getElementById('productionMeterPeriod');
  meterBtn.hidden = !meter;
  meterBtn.textContent = meter ? `Since ${new Date(meter.started_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : '';

  const toggle = document.getElementById('productionMeterBtn');
  toggle.hidden = !isOperator();
  toggle.textContent = meter ? 'Stop measuring' : 'Measure from now';
  toggle.title = meter
    ? 'Stop reading this item between full scans'
    : 'Read this item every minute or so from now on, for exact-as-possible rates';

  const stats = document.getElementById('productionStats');
  const note = document.getElementById('productionNote');
  const p = panelData && panelData.production;
  const unit = unitOf(panelItem && panelItem.kind);
  if (panelData && panelData.error && !p) {
    stats.innerHTML = '';
    note.textContent = panelData.error;
    return;
  }
  if (!p) {
    stats.innerHTML = '';
    note.textContent = panelData ? 'Nothing recorded for this item in that period.' : '';
    return;
  }
  stats.innerHTML = statRow('Made', p.made, p.rates.made, unit)
    + statRow('Used', p.used, p.rates.used, unit)
    + statRow('Net', p.net, p.rates.net, unit, true);
  const over = `Over ${formatDuration(p.seconds)}, ${p.changes} change${p.changes === 1 ? '' : 's'} recorded.`;
  note.textContent = `${over} ${readingText(p.reading)} Made and used are at least these: anything made and used `
    + 'between two readings cancels out. Net is exact.';
}

async function toggleMeter() {
  const key = panelKey();
  if (!key) return;
  const measuring = panelData && panelData.meter;
  const res = await fetch(measuring ? '/api/network/meters/stop' : '/api/network/meters', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ item: key }),
  }).catch(() => null);
  const data = res ? await res.json().catch(() => ({})) : {};
  if (!res || !res.ok) {
    showToast(data.error || 'Could not reach server.', true);
    return;
  }
  if (measuring) {
    if (panelPeriod === 'meter') panelPeriod = '1h';
    showToast('Stopped measuring.');
  } else {
    panelPeriod = 'meter';
    panelData = { ...(panelData || {}), meter: data.meter };
    showToast('Measuring from now - it’s read every minute or so.');
  }
  fetchPanel();
}

// ------------------------------------------------------------ Production dialog

export function openProductionList() {
  document.getElementById('productionModal').style.display = 'flex';
  renderListButtons();
  fetchList();
  clearInterval(listTimer);
  listTimer = setInterval(fetchList, REFRESH_MS);
}

function closeProductionList() {
  document.getElementById('productionModal').style.display = 'none';
  clearInterval(listTimer);
  listTimer = null;
}

function renderListButtons() {
  document.querySelectorAll('#productionListPeriods .range-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.period === listPeriod);
  });
  document.querySelectorAll('#productionListSorts .range-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.sort === listSort);
  });
}

async function fetchList() {
  const period = listPeriod, sort = listSort;
  try {
    const res = await fetch(`/api/network/production/top?period=${period}&sort=${sort}&limit=100`);
    const data = await res.json();
    if (period !== listPeriod || sort !== listSort) return;
    renderList(data);
  } catch (e) {
    document.getElementById('productionListNote').textContent = 'Could not reach server.';
  }
}

function itemCell(row) {
  const icon = row.icon ? `<img class="${iconClass('production-icon', row.icon)}" src="${escapeHtml(iconUrl(row.icon))}" alt="">`
    : '<span class="production-icon"></span>';
  return `${icon}<span class="production-name">${escapeHtml(nameText(row.name || row.item.split('|')[1]))}</span>`;
}

function perMinute(rate, unit, sign) {
  if (!rate) return '';
  const text = amountText(Math.abs(rate.per_minute)) + unit + '/min';
  return sign ? signed(rate.per_minute, text) : text;
}

function renderList(data) {
  listRows = data.items || [];
  const meters = data.meters || [];
  const op = isOperator();
  const meterHtml = meters.length ? meters.map((m, i) => {
    const unit = unitOf(m.kind);
    const s = m.since_start;
    return `<tr class="production-row" data-action="production-open-meter" data-index="${i}">`
      + `<td class="production-item">${itemCell(m)}</td>`
      + `<td>${s ? escapeHtml(formatDuration(s.seconds)) : 'just started'}</td>`
      + `<td>${escapeHtml(s ? perMinute(s.rates.made, unit) : '')}</td>`
      + `<td>${escapeHtml(m.last_10m ? perMinute(m.last_10m.made, unit) : '')}</td>`
      + `<td>${escapeHtml(s ? perMinute(s.rates.net, unit, true) : '')}</td>`
      + `<td>${op ? `<button class="range-btn" data-action="production-stop" data-item="${escapeHtml(m.item)}">Stop</button>` : ''}</td></tr>`;
  }).join('') : '';
  document.getElementById('productionMeters').hidden = !meters.length;
  document.getElementById('productionMetersBody').innerHTML = meterHtml;
  listMeters = meters;

  document.getElementById('productionListBody').innerHTML = listRows.map((r, i) => {
    const unit = unitOf(r.kind);
    return `<tr class="production-row" data-action="production-open" data-index="${i}">`
      + `<td class="production-item">${itemCell(r)}</td>`
      + `<td>${escapeHtml(perMinute(r.rates.made, unit))}</td>`
      + `<td>${escapeHtml(perMinute(r.rates.used, unit))}</td>`
      + `<td>${escapeHtml(perMinute(r.rates.net, unit, true))}</td>`
      + `<td>${escapeHtml(amountText(r.made) + unit)}</td></tr>`;
  }).join('');
  const shown = listRows.length;
  document.getElementById('productionListNote').textContent = shown
    ? `${data.total} item${data.total === 1 ? '' : 's'} moved${data.total > shown ? `, the top ${shown} shown` : ''}. `
      + 'Per minute over the period. Made and used are at least these: items not being measured are only read on '
      + 'full scans, so anything made and used in between cancels out. Open an item to measure it.'
    : 'Nothing moved in that period.';
}

function openRow(row) {
  if (!row) return;
  const [mod, internal, damage, kind, variant] = row.item.split('|');
  const dmg = damage === '' ? null : Number(damage);
  const it = findNetworkItem(mod || null, internal, dmg, kind || 'item', variant || null)
    || { mod: mod || null, internal, damage: dmg, kind: kind || 'item', variant: variant || null, name: row.name, icon: row.icon, size: row.current };
  closeProductionList();
  openItemHistory(it);
}

async function stopFromList(key) {
  const res = await fetch('/api/network/meters/stop', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ item: key }),
  }).catch(() => null);
  if (!res || !res.ok) showToast('Could not stop measuring it.', true);
  fetchList();
}

export function setupProductionActions() {
  delegateActions(document, {
    'production-period': (el) => { panelPeriod = el.dataset.period; renderPanel(); fetchPanel(); },
    'production-meter': () => toggleMeter(),
    'open-production': () => openProductionList(),
    'close-production': () => closeProductionList(),
    'production-list-period': (el) => { listPeriod = el.dataset.period; renderListButtons(); fetchList(); },
    'production-list-sort': (el) => { listSort = el.dataset.sort; renderListButtons(); fetchList(); },
    'production-open': (el) => openRow(listRows[Number(el.dataset.index)]),
    'production-open-meter': (el) => openRow(listMeters[Number(el.dataset.index)]),
    'production-stop': (el) => stopFromList(el.dataset.item),
  });
  onBackdropClick('productionModal', () => closeProductionList());
}
