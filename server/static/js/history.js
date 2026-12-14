// Item history popup and its chart.

import { bindItemRecipeTarget } from './item-shortcuts.js';
import { AUTH_USER, isOperator } from './auth.js';
import { openCraftRequestModal, showToast } from './craft-actions.js';
import { descriptionHtml, descriptionPlainText, nameText } from './description.js';
import {
  lastNetworkData,
  networkItemKey,
  pinnedItemKeys,
  toggleNetworkItemPin,
} from './network.js';
import { hideStockPanel, showStockPanel, stockThresholdsFor } from './stock.js';
import { hideProductionPanel, showProductionPanel } from './production.js';
import { setPageView } from './page-title.js';
import { ingredientsCpu } from './ingredients.js';
import { openKit } from './multiblock.js';
import { openRecipeViewer } from './recipe-viewer.js';
import { recipeItemKey } from './recipe-state.js';
import { activeTab, switchTab } from './tabs.js';
import {
  chartColors, copyText, delegateActions, escapeHtml, formatDuration, formatQty, formatRate, iconClass, iconUrl, onBackdropClick,
  onThemeChange,
} from './util.js';

// ---------- Item history popup ----------
let itemHistoryTarget = null;
let itemHistoryRange = 'day';
let itemHistoryChart = null;
let itemHistoryData = null;  // the last /api/network/history answer, for redrawing
let pendingItemFromUrl = null;  // set when the page loads (or a back/
                                 // forward nav lands) on /network/item/...
                                 // before the network snapshot has
                                 // actually arrived to look it up in -
                                 // holds the PARSED {mod,internal,
                                 // damage,kind} object, not a raw string

export function setPendingItemFromUrl(item) {
  pendingItemFromUrl = item;
}

// Clean path-based item URLs (/network/item/mod:internal:damage, or
// /network/item/internal for a fluid) instead of a JSON blob crammed
// into a query string - reuses the mod:internal:damage shape AE2
// already exposes items in natively, not new notation. kind is
// INFERRED from whether the identifier contains a colon, not its own
// segment: a fluid's internal name never contains one (the same
// heuristic already trusted elsewhere in this codebase - see the
// Cryotheum fix), while an item's mod:internal always does. damage
// is omitted from the URL entirely when it's 0 (the common case for
// non-variant items), defaulting back to 0 on parse when absent. An
// NBT variant (the server's item `variant`) follows a "~":
// mod:internal:damage~variant - damage then always present.
export const NETWORK_ITEM_PATH_PREFIX = '/network/item/';

export function itemUrlPath(it) {
  // Essentia: "@" and the aspect tag - "@" is in no fluid or item name.
  if (it.kind === 'essentia') {
    return NETWORK_ITEM_PATH_PREFIX + '@' + encodeURIComponent(it.internal);
  }
  if (it.kind === 'fluid') {
    return NETWORK_ITEM_PATH_PREFIX + encodeURIComponent(it.internal);
  }
  const parts = [it.mod || '', it.internal];
  if (it.damage || it.variant) parts.push(it.damage || 0);  // omit when 0/falsy
  const path = NETWORK_ITEM_PATH_PREFIX + parts.map(p => encodeURIComponent(String(p))).join(':');
  return it.variant ? path + '~' + encodeURIComponent(it.variant) : path;
}

// Returns null if pathname isn't an item URL at all - distinct from
// returning a parsed object, so callers can tell "not an item page"
// from "an item page with fields to use."
export function parseItemUrlPath(pathname) {
  if (!pathname.startsWith(NETWORK_ITEM_PATH_PREFIX)) return null;
  const full = pathname.slice(NETWORK_ITEM_PATH_PREFIX.length);
  if (!full) return null;
  const tilde = full.indexOf('~');
  const raw = tilde < 0 ? full : full.slice(0, tilde);
  const variant = tilde < 0 ? null : (decodeURIComponent(full.slice(tilde + 1)) || null);
  const parts = raw.split(':').map(p => decodeURIComponent(p));
  if (parts.length === 1 && parts[0].startsWith('@')) {
    return { mod: null, internal: parts[0].slice(1), damage: null, kind: 'essentia', variant: null };
  }
  if (parts.length === 1) {
    return { mod: null, internal: parts[0], damage: null, kind: 'fluid', variant: null };
  }
  const mod = parts[0] || null;
  const internal = parts[1];
  const damage = parts.length >= 3 ? parseInt(parts[2], 10) : 0;
  return { mod, internal, damage, kind: 'item', variant };
}

function itemHistoryQueryParams(it) {
  const params = new URLSearchParams();
  if (it.mod) params.set('mod', it.mod);
  params.set('internal', it.internal);
  if (it.damage != null) params.set('damage', it.damage);
  params.set('kind', it.kind || 'item');
  if (it.variant) params.set('variant', it.variant);
  return params;
}

// A Forestry genome item of one species (recipe-book entries know only that).
export function findNetworkSpecies(mod, internal, damage, species) {
  const items = (lastNetworkData && lastNetworkData.items) || [];
  return items.find(it => it.species === species && it.mod === mod && it.internal === internal
    && it.damage === damage) || null;
}

export function findNetworkItem(mod, internal, damage, kind, variant) {
  const items = (lastNetworkData && lastNetworkData.items) || [];
  return items.find(it =>
    (it.mod || null) === (mod || null) &&
    it.internal === internal &&
    (it.damage != null ? it.damage : null) === (damage != null ? damage : null) &&
    (it.kind || 'item') === (kind || 'item') &&
    (it.variant || null) === (variant || null));
}

// Crafting job items (ingredients, final_output) carry name/mod/
// internal/damage/icon but not isCraftable or kind - those are
// network-browser-specific fields. If the same item also shows up in
// the last network scan, borrow its richer data (isCraftable in
// particular, so the "Request Craft" button in the history popup
// works correctly) rather than always showing a plain history view
// with no craft option just because the crafting payload itself
// doesn't carry that field.
//
// kind is INFERRED, not assumed to always be "item": AE2's crafting-
// CPU item tracking is genuinely item-shaped, but GT's Fluid
// Discretizer can expose a real fluid AS a pseudo-item within that
// same item-shaped data - the exact same "bare, no-colon name means
// this is actually a fluid" pattern already established for icon
// resolution (see resolve_icon()/split_mod_name() elsewhere in this
// codebase). A bare name means no mod prefix survives the split, so
// mod ends up null here specifically for that case - confirmed by a
// real mismatch (Cryotheum): network_browser.lua correctly recorded
// its history as kind=fluid via the real getFluidsInNetwork() call,
// while this function was unconditionally tagging the same
// substance kind=item when clicked from a crafting ingredient,
// splitting one substance's history across two disagreeing
// identities that never actually shared data.
export function openItemHistoryFromCraft(mod, internal, damage, name, icon) {
  if (!internal) return;
  const kind = mod ? 'item' : 'fluid';
  const networkMatch = findNetworkItem(mod, internal, damage, kind);
  openItemHistory({
    name: name,
    mod: mod,
    internal: internal,
    damage: damage,
    icon: (networkMatch && networkMatch.icon) || icon || null,
    size: networkMatch ? networkMatch.size : null,
    isCraftable: networkMatch ? !!networkMatch.isCraftable : false,
    kind: kind,
  });
}

function readDamageFromDataset(raw) {
  if (raw === '' || raw === undefined) return null;
  const n = parseInt(raw, 10);
  return isNaN(n) ? null : n;
}

function openItemFromLink(link) {
  openItemHistoryFromCraft(
    link.dataset.mod || null,
    link.dataset.internal || null,
    readDamageFromDataset(link.dataset.damage),
    link.dataset.name || '?',
    link.dataset.icon || null);
}

export function setupCraftHistoryLinks() {
  // Event delegation, same reasoning as the network grid's tooltip -
  // links in the crafts container, the ingredients grid and the craft
  // history come and go with every poll's redraw, so per-element
  // listeners would need rebinding each time.
  for (const id of ['root', 'jobLinkNote', 'ingredientsModal', 'craftHistory', 'craftStats']) {
    const container = document.getElementById(id);
    bindItemRecipeTarget(container, '.item-history-link, .craft-title', cell => {
      const link = cell.matches('.item-history-link') ? cell : cell.querySelector('.item-history-link');
      if (!link?.dataset.internal) return null;
      return { mod: link.dataset.mod || null, internal: link.dataset.internal,
        damage: readDamageFromDataset(link.dataset.damage) ?? 0,
        kind: link.dataset.kind || (link.dataset.mod ? 'item' : 'fluid') };
    });
    container.addEventListener('click', (e) => {
      const link = e.target.closest('.item-history-link');
      if (link) openItemFromLink(link);
    });
    // Focusable links (tabindex) open with Enter or Space, as a button does.
    container.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const link = e.target.closest('.item-history-link[tabindex]');
      if (!link || link !== e.target) return;
      e.preventDefault();  // Space would scroll the page
      openItemFromLink(link);
    });
  }
}

// Called once network data is actually available - either right
// after the initial fetch on page load, or after a back/forward nav
// lands on an item URL. Only ever tries once per pending key: if the
// item genuinely isn't in this network, retrying forever on every
// subsequent poll wouldn't find it either.
export function tryOpenItemFromUrl() {
  if (!pendingItemFromUrl) return;
  if (!lastNetworkData || !lastNetworkData.items || lastNetworkData.items.length === 0) return;
  const parsed = pendingItemFromUrl;
  pendingItemFromUrl = null;
  const match = findNetworkItem(parsed.mod, parsed.internal, parsed.damage, parsed.kind, parsed.variant);
  if (match) openItemHistory(match, false);  // false: don't push a NEW url, we're already at this one
}

export function openItemHistory(it, pushUrl) {
  if (pushUrl === undefined) pushUrl = true;

  // Opens over whatever tab it's clicked on - a crafting card's or the
  // ingredients dialog's item stays on the Crafts tab, the ingredients
  // dialog under it. Its URL is still /network/item/..., so it can be
  // shared and a reload opens it; the history entry remembers the tab
  // (and ingredients dialog) it was opened over, so Back and the close
  // button return there (see applyHistoryState in tabs.js).
  itemHistoryTarget = it;
  itemHistoryRange = 'day';
  document.querySelectorAll('#itemHistoryRangeButtons .range-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.range === 'day');
  });

  const itemName = nameText(it.name || '?') + (it.variant_name ? ' (' + nameText(it.variant_name) + ')' : '');
  document.getElementById('itemHistoryName').textContent = itemName;
  setPageView('item', itemName);
  const iconEl = document.getElementById('itemHistoryIcon');
  if (it.icon) {
    iconEl.src = iconUrl(it.icon);
    iconEl.className = iconClass('modal-icon', it.icon);
    iconEl.style.display = '';
  } else {
    iconEl.style.display = 'none';
  }

  // Fast initial paint from whatever quantity we already have (from
  // the network snapshot, or a cross-referenced match if opened from
  // a crafting ingredient) - refined below once fetchItemHistory's
  // own more authoritative "latest" value comes back.
  updateItemHistoryCurrent(it.size, it.kind);
  updateItemHistoryTrend(null);
  updateItemHistoryInfo(null);
  updateItemHistoryPinButton(it);

  document.getElementById('itemHistoryCraftBtn').style.display = (it.isCraftable && isOperator()) ? '' : 'none';
  document.getElementById('itemHistoryKitBtn').hidden = true;
  document.getElementById('itemHistoryRecipesBtn').hidden = !recipeItemKey(it);
  showStockPanel(it);
  showProductionPanel(it);
  document.getElementById('itemHistoryModal').style.display = 'flex';

  if (pushUrl) {
    history.pushState({ view: 'item', tab: activeTab, cpu: ingredientsCpu(), item: it }, '', itemUrlPath(it));
  }

  fetchItemHistory();
}

// Closing it by hand: when the page pushed its history entry, that's a
// Back, so the entry doesn't stay behind for Back to reopen - the
// popstate that follows hides it (applyHistoryState in tabs.js). A
// page loaded on the item's URL has no entry before it to go back to.
export function closeItemHistory() {
  if (history.state && history.state.view === 'item') {
    history.back();
    return;
  }
  hideItemHistory();
  if (activeTab === 'network') {
    history.pushState({ view: 'network' }, '', '/network');
  }
}

export function hideItemHistory() {
  document.getElementById('itemHistoryModal').style.display = 'none';
  setPageView('item', '');
  itemHistoryTarget = null;
  itemHistoryData = null;
  hideStockPanel();
  hideProductionPanel();
  if (itemHistoryChart) {
    itemHistoryChart.destroy();
    itemHistoryChart = null;
  }
}

function setItemHistoryRange(range) {
  itemHistoryRange = range;
  document.querySelectorAll('#itemHistoryRangeButtons .range-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.range === range);
  });
  fetchItemHistory();
}

async function fetchItemHistory() {
  if (!itemHistoryTarget) return;
  try {
    const params = itemHistoryQueryParams(itemHistoryTarget);
    params.set('range', itemHistoryRange);
    const res = await fetch('/api/network/history?' + params.toString());
    const data = await res.json();
    updateItemHistoryInfo(data.info);
    document.getElementById('itemHistoryKitBtn').hidden = !data.multiblock;
    renderItemHistoryChart(data);
  } catch (e) {
    const emptyEl = document.getElementById('itemHistoryEmpty');
    emptyEl.style.display = 'block';
    emptyEl.textContent = 'Could not reach server.';
    document.getElementById('itemHistoryChart').style.display = 'none';
  }
}

// What the game data says about the item (/api/network/history's
// info), below the header, kept small so the chart stays in view. A
// description of a line or two is shown as it is, in plain text. A
// longer one (a multiblock's) is collapsed to its first line; opened,
// it's the game-style tooltip box ending with the mod's name, as NEI
// shows it, with a Shift button where Shift shows more. Whether it's
// open is remembered per viewer. Then the ore-dictionary names, each a
// search.
const DESCRIPTION_OPEN_KEY = 'gtnhCraftMonitor.itemDescriptionOpen';
const SHORT_DESCRIPTION_LINES = 2;
let itemHistoryInfo = null;
let itemHistoryShift = false;

function updateItemHistoryInfo(info) {
  itemHistoryInfo = info || null;
  itemHistoryShift = false;
  renderItemHistoryInfo();
}

function renderItemHistoryInfo() {
  const info = itemHistoryInfo || {};
  const lines = info.description ? descriptionPlainText(info.description).split('\n').filter(l => l.trim()) : [];
  const long = lines.length > SHORT_DESCRIPTION_LINES || !!info.shift_description;

  const shortEl = document.getElementById('itemHistoryShort');
  shortEl.textContent = long ? '' : lines.join(' \u00b7 ');
  shortEl.hidden = long || !lines.length;

  const details = document.getElementById('itemHistoryDetails');
  details.hidden = !long;
  if (long) {
    let open = false;
    try { open = localStorage.getItem(DESCRIPTION_OPEN_KEY) === '1'; } catch (e) { /* closed */ }
    details.open = open;
    document.getElementById('itemHistorySummary').textContent = lines[0] || '';
    document.getElementById('itemHistoryMore').textContent = lines.length > 1 ? `(+${lines.length - 1} line${lines.length > 2 ? 's' : ''})` : '';
    const text = (itemHistoryShift && info.shift_description) || info.description || '';
    const modLine = info.mod_name ? `<span class="game-text-mod">${escapeHtml(info.mod_name)}</span>` : '';
    document.getElementById('itemHistoryDescription').innerHTML =
      descriptionHtml(text) + (text && modLine ? '\n' : '') + modLine;
    const shiftBtn = document.getElementById('itemHistoryShiftBtn');
    shiftBtn.hidden = !info.shift_description;
    shiftBtn.classList.toggle('active', itemHistoryShift);
    shiftBtn.setAttribute('aria-pressed', String(itemHistoryShift));
  }

  const ore = info.ore || [];
  document.getElementById('itemHistoryOre').innerHTML = ore.length
    ? 'Ore dictionary: ' + ore.map(name =>
      `<button class="history-ore-name" data-action="history-ore-search" data-ore="${escapeHtml(name)}" title="Search the network for $${escapeHtml(name)}">${escapeHtml(name)}</button>`,
    ).join(' ')
    : '';
  document.getElementById('itemHistoryInfo').hidden = shortEl.hidden && details.hidden && !ore.length;
}

// Closes the dialog and searches the network for an ore name.
function searchOreName(name) {
  hideItemHistory();
  if (activeTab === 'network') history.pushState({ view: 'network' }, '', '/network');
  else switchTab('network');
  const input = document.getElementById('networkSearch');
  input.value = '$' + name;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.focus();
}

function updateItemHistoryCurrent(size, kind) {
  const el = document.getElementById('itemHistoryCurrent');
  if (size == null) {
    el.textContent = '';
    return;
  }
  const unit = kind === 'fluid' ? ' mB' : '';
  el.textContent = 'Currently stored: ' + Math.round(size).toLocaleString() + unit;
}

const TREND_RANGE_LABELS = {
  hour: 'over the past hour', day: 'over the past day', week: 'over the past week',
  month: 'over the past month', lifetime: 'all time',
};

// "−1.2k/h over the past day · runs out in 3d 4h" under the stored
// amount, for the selected range. Blank when the history is too short
// to say, or the amount hasn't moved.
export function itemTrendText(trend, range, kind) {
  if (!trend) return '';
  const rate = formatRate(trend.per_second, kind === 'fluid' ? ' mB' : '');
  if (!rate) return '';
  let text = `${rate} ${TREND_RANGE_LABELS[range]}`;
  if (trend.seconds_to_empty != null) text += ` \u00b7 runs out in ${formatDuration(trend.seconds_to_empty)}`;
  return text;
}

function updateItemHistoryTrend(data) {
  const el = document.getElementById('itemHistoryTrend');
  const trend = data && data.trend;
  el.textContent = data ? itemTrendText(trend, data.range, itemHistoryTarget && itemHistoryTarget.kind) : '';
  el.classList.toggle('trend-up', !!el.textContent && trend.per_second > 0);
  el.classList.toggle('trend-down', !!el.textContent && trend.per_second < 0);
}

export function updateItemHistoryPinButton(it) {
  const btn = document.getElementById('itemHistoryPinBtn');
  btn.style.display = AUTH_USER ? '' : 'none';  // pins are per-user
  const isPinned = pinnedItemKeys.has(networkItemKey(it.mod, it.internal, it.damage, it.kind, it.variant));
  btn.classList.toggle('pinned', isPinned);
  btn.title = isPinned ? 'Unpin this item' : 'Pin this item';
}

// Matches the server's own ITEM_HISTORY_RANGE_SECONDS - duplicated
// here only to compute the chart's fixed axis window client-side;
// the actual query range enforcement still happens server-side.
// Shared by both charts (item history AND power) - same range keys,
// same second values on both the client and server side.
export const CHART_RANGE_SECONDS_JS = { hour: 3600, day: 86400, week: 7 * 86400, month: 30 * 86400, lifetime: null };

// Forces 24-hour, no-seconds formatting throughout the time scale -
// HH is 24-hour in date-fns's token format (hh would be 12-hour with
// AM/PM, easy to mix up). Two SEPARATE Chart.js options need this,
// not one: displayFormats controls the AXIS TICK labels (already
// fixed once before), while tooltipFormat controls the HOVER
// TOOLTIP's title specifically - a completely different formatting
// path that fixing displayFormats alone doesn't touch, which is
// exactly why the tooltip kept showing 12h (and seconds) after the
// axis itself was already fixed. Without an explicit tooltipFormat,
// Chart.js falls back to the date-fns adapter's own locale-default
// formatting, same underlying "don't trust locale defaults for
// this" issue as before, just surfacing through a different option.
const CHART_TIME_DISPLAY_FORMATS = {
  minute: 'HH:mm',
  hour: 'HH:mm',
  day: 'MMM d',
  week: 'MMM d',
  month: 'MMM yyyy',
};
export const CHART_TIME_CONFIG = {
  displayFormats: CHART_TIME_DISPLAY_FORMATS,
  tooltipFormat: 'MMM d, HH:mm',  // minute precision - seconds add
                                  // nothing useful when hovering a
                                  // chart point, only visual noise
};
// Both charts' time axis. autoSkipPadding: Chart.js's default leaves
// labels touching on a phone-width chart ("16:0019:0022:00").
export function chartXTicks(colors) {
  return { color: colors.muted, maxRotation: 0, autoSkip: true, autoSkipPadding: 16 };
}

// Again from the last data, when only the stock rules' lines changed.
export function redrawItemHistoryChart() {
  if (itemHistoryTarget && itemHistoryData) renderItemHistoryChart(itemHistoryData);
}

// A stock rule's threshold, as a flat dashed line across the chart.
function thresholdDataset(line, axisMin, axisMax, firstX) {
  const colors = chartColors();
  const color = line.label === 'Alert below' ? colors.alert : colors.refill;
  return {
    label: line.label,
    data: [{ x: axisMin ?? firstX, y: line.value }, { x: axisMax, y: line.value }],
    borderColor: color,
    borderDash: [6, 4],
    borderWidth: 1.5,
    pointRadius: 0,
    fill: false,
    stepped: false,
  };
}

function renderItemHistoryChart(data) {
  itemHistoryData = data;
  const points = data.points || [];
  const emptyEl = document.getElementById('itemHistoryEmpty');
  const canvas = document.getElementById('itemHistoryChart');

  // data.latest reflects the actual last-recorded value (including
  // the carried-forward leading point for a bounded range - see the
  // server-side comment on why that exists), which is more
  // authoritative than whatever openItemHistory had on hand when the
  // popup first opened - update the display once this real answer
  // arrives, even if a range with no history at all leaves it blank.
  if (data.latest) {
    updateItemHistoryCurrent(data.latest.size, itemHistoryTarget && itemHistoryTarget.kind);
  }
  updateItemHistoryTrend(data);

  if (points.length === 0) {
    emptyEl.style.display = 'block';
    emptyEl.textContent = 'No history yet for this item.';
    canvas.style.display = 'none';
    if (itemHistoryChart) { itemHistoryChart.destroy(); itemHistoryChart = null; }
    return;
  }
  emptyEl.style.display = 'none';
  canvas.style.display = '';

  const nowMs = Date.now();
  // {x, y} objects, not a separate labels array - the natural shape
  // for a genuine time scale, where each point carries its own real
  // position rather than relying on index-alignment with a parallel
  // label list.
  const chartPoints = points.map(p => ({ x: p.t * 1000, y: p.size }));
  // A step line only ever holds forward to its NEXT point - without
  // this, an item that hasn't changed recently would visually stop
  // short of the chart's right edge, leaving dead space, even though
  // the value is still genuinely holding right up to now. Appending
  // a synthetic point at the current moment (same value as the last
  // real one) extends the step correctly through to "now" - mirrors
  // the server's own leading-point logic, just for the trailing edge.
  const last = chartPoints[chartPoints.length - 1];
  if (last && last.x < nowMs) {
    chartPoints.push({ x: nowMs, y: last.y });
  }

  const rangeSeconds = CHART_RANGE_SECONDS_JS[data.range];
  // Bounded ranges get a FIXED axis window (now - range to now), so
  // "day" always genuinely shows a full day, evenly spaced by real
  // time, regardless of how few or many actual changes happened
  // inside it - rather than auto-fitting to just the actual data's
  // own span, which is what caused uneven, seemingly-random tick
  // spacing for a sparse, change-only-recorded series. Lifetime has
  // no fixed lower bound by definition, so it's left auto-fitted.
  const axisMin = rangeSeconds ? nowMs - rangeSeconds * 1000 : undefined;
  const axisMax = nowMs;
  const thresholds = stockThresholdsFor(itemHistoryTarget)
    .map(line => thresholdDataset(line, axisMin, axisMax, chartPoints[0].x));

  if (itemHistoryChart) {
    itemHistoryChart.data.datasets[0].data = chartPoints;
    itemHistoryChart.data.datasets.splice(1, Infinity, ...thresholds);
    itemHistoryChart.options.scales.x.min = axisMin;
    itemHistoryChart.options.scales.x.max = axisMax;
    itemHistoryChart.update('none');
    return;
  }

  const ctx = canvas.getContext('2d');
  const colors = chartColors();
  itemHistoryChart = new Chart(ctx, {
    type: 'line',
    data: {
      datasets: [{
        label: 'Quantity',
        data: chartPoints,
        // Item quantity is a step function (constant, then jumps),
        // not a continuously-sampled signal like power draw - a
        // straight diagonal line between two real recorded values
        // would visually imply a gradual change that never actually
        // happened. 'after' holds each value until the NEXT recorded
        // change, matching how the data was actually captured
        // (change-only rows, see the server-side comment). This
        // reads correctly now that the x-axis is a genuine time
        // scale - on the old category axis, evenly-spaced-by-index
        // points made every gap look the same length regardless of
        // how much real time it actually spanned.
        stepped: 'after',
        borderColor: colors.line,
        backgroundColor: colors.fill,
        fill: true,
        pointRadius: 0,
        borderWidth: 2,
      }, ...thresholds],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: 'index', axis: 'x', intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          // Only the item's amount - not the stock rules' flat
          // threshold lines, which have just two points each.
          filter: (item) => item.datasetIndex === 0,
          callbacks: {
            label: (item) => 'Quantity: ' + Math.round(item.parsed.y).toLocaleString(),
          },
        },
      },
      scales: {
        x: {
          type: 'time',
          min: axisMin,
          max: axisMax,
          time: CHART_TIME_CONFIG,
          ticks: chartXTicks(colors),
          grid: { color: 'rgba(128,128,128,0.1)' },
        },
        // Whole-number ticks: a few items would otherwise get ticks at
        // 0.2, 0.4... that formatQty() rounds to repeated labels.
        y: {
          beginAtZero: true,
          ticks: { color: colors.muted, precision: 0, callback: (v) => formatQty(v) },
          grid: { color: 'rgba(128,128,128,0.1)' },
        },
      },
    },
  });
}

function requestCraftFromHistory() {
  if (!itemHistoryTarget) return;
  const it = itemHistoryTarget;
  closeItemHistory();
  openCraftRequestModal(it);
}

// The dialog's URL is the item's page (with its range and machine, if
// any): what the link button copies.
async function copyItemLink() {
  if (await copyText(location.href)) showToast('Link to this item copied.');
  else showToast('Could not copy the link.', true);
}

export function setupHistoryActions() {
  // A chart takes its colours when built (chartColors), so a new theme rebuilds it.
  onThemeChange(() => {
    if (!itemHistoryChart) return;
    itemHistoryChart.destroy();
    itemHistoryChart = null;
    redrawItemHistoryChart();
  });
  delegateActions(document, {
    'history-recipes': () => { if (itemHistoryTarget) openRecipeViewer(recipeItemKey(itemHistoryTarget)); },
    'history-range': (el) => setItemHistoryRange(el.dataset.range),
    'history-pin': () => toggleNetworkItemPin(itemHistoryTarget),
    'close-history': () => closeItemHistory(),
    'copy-item-link': () => copyItemLink(),
    'craft-from-history': () => requestCraftFromHistory(),
    'kit-from-history': () => {
      const it = itemHistoryTarget;
      if (it) openKit(`${it.mod}:${it.internal}:${it.damage}`);
    },
    'history-shift': () => {
      itemHistoryShift = !itemHistoryShift;
      renderItemHistoryInfo();
    },
    'history-ore-search': (el) => searchOreName(el.dataset.ore),
  });
  onBackdropClick('itemHistoryModal', () => closeItemHistory());
  document.getElementById('itemHistoryDetails').addEventListener('toggle', (e) => {
    try { localStorage.setItem(DESCRIPTION_OPEN_KEY, e.target.open ? '1' : '0'); } catch (err) { /* per-viewer nicety only */ }
  });
}
