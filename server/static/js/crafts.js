// Crafts tab: CPU status polling and rendering, pins, completion
// notifications.

import { connectNoteHtml } from './agents.js';
import { AUTH_USER, expireAuthentication, isOperator } from './auth.js';
import { refreshCraftHistory } from './craft-history.js';
import { refreshCraftStats } from './craft-stats.js';
import { openCancelConfirmModal, pendingCancelCpus } from './craft-actions.js';
import { setCraftOptionsSupport } from './craft-options.js';
import { ingredientCount, openIngredientsModal, refreshIngredientsModal } from './ingredients.js';
import { afterCraftsRender, isLinkedJob } from './job-link.js';
import { nameText } from './description.js';
import { craftsBadge, setTabBadge } from './tab-badges.js';
import {
  delegateActions, docsUrl, escapeHtml, formatDuration, formatRelativeTime, iconClass, iconUrl, PIN_ICON,
  pollFetch, updateHtml,
} from './util.js';

// Toggle-open state of the idle-CPU section, which has to survive the
// 3s auto-refresh (the markup sets open or not, and the redraw follows it).
let idleSectionOpen = false;

// pinnedCpus and completedPins are now just local caches of what the
// server told us on the last poll - reassigned wholesale each refresh
// rather than mutated incrementally, since the server is the source
// of truth now.
let pinnedCpus = new Set();
let completedPins = [];

// For signing out - other modules can read these but not reassign them.
export function clearPins() {
  pinnedCpus = new Set();
  completedPins = [];
}

// Tracks which completion ids have already shown a desktop
// Cross-tab notification claim, via localStorage (shared across ALL
// tabs of this origin, unlike sessionStorage which is per-tab) - the
// FIRST tab to see a new completion "claims" it here before actually
// firing the Notification, so a second tab (two tabs of this page
// open at once is completely ordinary) doesn't also notify for the
// exact same thing. Confirmed as a real, well-supported cause of
// duplicate notifications - refreshPinsAndCompletions() is only
// ever called from ONE recurring place (the main 3s refresh() loop),
// entirely unrelated to the network tab's own scan polling, so a
// "new scan" isn't a plausible second cause here.
const LS_NOTIFIED_COMPLETION_IDS = 'gtnhCraftMonitor.notifiedCompletionIds';

const MONITOR_DOCS_URL = docsUrl('in-game.md#crafting-monitor');
const CPU_NAMES_DOCS_URL = docsUrl('in-game.md#cpu-names');
// After the name of a CPU without one of its own (none, or one another
// CPU shares), which craft_monitor.lua's get_cpus() made up from its
// size (or the server's name_cpus(), for older scripts). A link, so a
// tap on a phone, where there's no hover for the title, opens the docs
// that say the same.
const AUTO_NAME_HINT = 'This name is made up: the CPU has none, or shares it with another CPU, so its size was added. '
  + 'To give it a name of its own, Shift + right-click one of its blocks with Wire Cutters: that keeps its pins and history steady.';
const AUTO_NAME_MARK = `<a class="cpu-auto" href="${CPU_NAMES_DOCS_URL}" target="_blank" rel="noopener" `
  + `title="${AUTO_NAME_HINT}" aria-label="Made-up name: ${AUTO_NAME_HINT}">?</a>`;

function loadClaimedIds() {
  try {
    const raw = localStorage.getItem(LS_NOTIFIED_COMPLETION_IDS);
    return raw ? new Set(JSON.parse(raw)) : new Set();
  } catch (e) {
    return new Set();
  }
}
function saveClaimedIds(set) {
  try {
    localStorage.setItem(LS_NOTIFIED_COMPLETION_IDS, JSON.stringify(Array.from(set)));
  } catch (e) { /* ignore */ }
}

// Seeded from the FIRST completions fetch after this page loaded,
// with every id already present marked as "already handled" WITHOUT
// ever firing a Notification for it - this is what makes a reload
// never re-notify for something that was already pending before
// this page started polling. A plain refresh and actually closing
// and reopening the tab are deliberately treated identically here
// (an earlier version of this logic tried to tell them apart via
// sessionStorage vs a fresh context, reasoning a "genuinely new
// session" re-notifying for what's still pending was fine - that
// was a real, reported wrong call: only a completion that arrives
// AFTER this baseline is established, i.e. the craft status
// genuinely changed while this page was already open, should ever
// trigger a real notification, regardless of how the page came to
// be freshly loaded).
let seenCompletionIds = null;  // null until the baseline fetch resolves

export let lastData = null;  // cached so pin/unpin can re-render immediately
                       // instead of waiting up to 3s for the next poll
let lastFetchAt = null;  // client-side Date.now() of the last successful fetch

export function setupCraftsActions() {
  delegateActions(document, {
    'toggle-notifications': () => toggleNotifications(),
  });
  const root = document.getElementById('root');
  delegateActions(root, {
    'toggle-pin': (el) => togglePin(el.dataset.cpu),
    'cancel-craft': (el) => openCancelConfirmModal(el.dataset.cpu),
    'open-ingredients': (el) => openIngredientsModal(el.dataset.cpu, lastData),
    'acknowledge': (el) => acknowledgePin(el.dataset.completionId),
    'acknowledge-all': () => acknowledgeAllPins(),
  });
}

async function togglePin(name) {
  const isPinned = pinnedCpus.has(name);
  try {
    if (isPinned) {
      await fetch('/api/pins/unpin', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cpu_name: name }),
      });
    } else {
      const res = await fetch('/api/pins', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cpu_name: name }),
      });
      if (!res.ok) {
        // Most likely: the CPU went idle between this card rendering
        // and you clicking pin (the button is disabled for idle CPUs,
        // but that's a rendered-a-few-seconds-ago snapshot, not a
        // live guarantee). Just refresh silently rather than pinning.
        await refreshPinsAndCompletions();
        if (lastData) render(lastData);
        return;
      }
    }
  } catch (e) {
    return;
  }
  await refreshPinsAndCompletions();
  if (lastData) render(lastData);
}

async function acknowledgePin(id) {
  try {
    await fetch(`/api/completions/${encodeURIComponent(id)}/ack`, { method: 'POST' });
  } catch (e) { /* ignore */ }
  await refreshPinsAndCompletions();
  if (lastData) render(lastData);
}

async function acknowledgeAllPins() {
  try {
    await fetch('/api/completions/ack-all', { method: 'POST' });
  } catch (e) { /* ignore */ }
  await refreshPinsAndCompletions();
  if (lastData) render(lastData);
}

export async function refreshPinsAndCompletions() {
  const user = AUTH_USER;
  if (!AUTH_USER) {
    pinnedCpus = new Set();
    completedPins = [];
    return;
  }
  try {
    const [pinsRes, completionsRes] = await Promise.all([
      pollFetch('/api/pins'),
      pollFetch('/api/completions'),
    ]);
    if (pinsRes.status === 401 || completionsRes.status === 401) {
      expireAuthentication(user);
      return;
    }
    if (!pinsRes.ok || !completionsRes.ok) return;
    const pinsData = await pinsRes.json();
    const completionsData = await completionsRes.json();
    if (AUTH_USER !== user) return;
    pinnedCpus = new Set(pinsData.pins || []);
    completedPins = completionsData.completions || [];
    notifyNewCompletions(completedPins);
  } catch (e) {
    // leave whatever we last had in place
  }
}

function notifyNewCompletions(completions) {
  const currentIds = new Set(completions.map(c => c.id));

  if (seenCompletionIds === null) {
    // First call since this page loaded - establish the baseline
    // only, no notifications fired for anything already pending.
    seenCompletionIds = currentIds;
    return;
  }

  const claimed = loadClaimedIds();
  let claimedChanged = false;

  for (const c of completions) {
    if (!seenCompletionIds.has(c.id)) {
      seenCompletionIds.add(c.id);
      // Genuinely new since this page's baseline - but still only
      // actually notify if no OTHER tab has already claimed this
      // exact completion id first.
      if (!claimed.has(c.id)) {
        claimed.add(c.id);
        claimedChanged = true;
        notifyCraftDone(c.id, c.itemName, c.icon, c.status);
      }
    }
  }

  // Prune ids no longer pending (acknowledged/dismissed) from BOTH
  // sets - ids are never reused, so there's nothing to gain by
  // tracking them indefinitely once they can't come back.
  for (const id of Array.from(seenCompletionIds)) {
    if (!currentIds.has(id)) seenCompletionIds.delete(id);
  }
  for (const id of Array.from(claimed)) {
    if (!currentIds.has(id)) {
      claimed.delete(id);
      claimedChanged = true;
    }
  }

  if (claimedChanged) saveClaimedIds(claimed);
}

// The switch in the settings menu. Browsers don't let a page revoke
// its own notification permission, so "off" is this app's own flag
// on top of it. Nothing stored means the pre-switch behaviour: on
// exactly when permission was already granted.
const LS_NOTIFICATIONS = 'gtnhCraftMonitor.notifications';

// Android Chrome throws on `new Notification()` from a page, and iOS
// only shows notifications through a service worker - so register
// one when the browser has them and show notifications through it.
let swRegistration = Promise.resolve(null);

export function setupNotifications() {
  if ('serviceWorker' in navigator && window.isSecureContext) {
    swRegistration = navigator.serviceWorker.register('/sw.js').catch(() => null);
  }
  updateNotifToggle();
}

function notificationsOn() {
  return !notificationsBlocker() && Notification.permission === 'granted' && notificationsWanted();
}

function base64UrlBytes(text) {
  const base64 = text.replace(/-/g, '+').replace(/_/g, '/');
  return Uint8Array.from(atob(base64 + '='.repeat((4 - base64.length % 4) % 4)), c => c.charCodeAt(0));
}

function postJson(url, body) {
  return fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

// Web Push (gcm/push.py): with the switch on, this browser's push
// subscription is saved on the server under the signed-in user, so a
// finished craft reaches it with no tab open. Called on sign-in and
// whenever the switch changes; safe to call any time.
export async function syncPushSubscription() {
  const registration = await swRegistration;
  if (!registration || !('PushManager' in window) || !AUTH_USER) return;
  try {
    let subscription = await registration.pushManager.getSubscription();
    if (!notificationsOn()) {
      if (subscription) await forgetSubscription(subscription);
      return;
    }
    const { publicKey } = await (await fetch('/api/push/key')).json();
    const key = base64UrlBytes(publicKey);
    // One made for another server key (the data directory was reset,
    // say) can never be delivered to - replace it.
    const existingKey = subscription && subscription.options.applicationServerKey;
    if (existingKey && new Uint8Array(existingKey).join() !== key.join()) {
      await subscription.unsubscribe();
      subscription = null;
    }
    if (!subscription) {
      subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
    }
    await postJson('/api/push/subscribe', subscription.toJSON());
  } catch (e) {
    // No push then - the open page still notifies on its own.
  }
}

// On sign-out: pushes for this user must stop reaching this browser.
export async function dropPushSubscription() {
  const registration = await swRegistration;
  if (!registration || !('PushManager' in window)) return;
  try {
    const subscription = await registration.pushManager.getSubscription();
    if (subscription) await forgetSubscription(subscription);
  } catch (e) { /* ignore */ }
}

async function forgetSubscription(subscription) {
  await postJson('/api/push/unsubscribe', { endpoint: subscription.endpoint }).catch(() => {});
  await subscription.unsubscribe();
}

function notificationsWanted() {
  let stored = null;
  try { stored = localStorage.getItem(LS_NOTIFICATIONS); } catch (e) { /* ignore */ }
  if (stored === 'off') return false;
  if (stored === 'on') return true;
  return 'Notification' in window && Notification.permission === 'granted';
}

function setNotificationsWanted(on) {
  try { localStorage.setItem(LS_NOTIFICATIONS, on ? 'on' : 'off'); } catch (e) { /* ignore */ }
}

// Why the switch can't be turned on here, or '' if it can.
function notificationsBlocker() {
  // Checked first: over plain http:// browsers hide the API entirely,
  // and "not supported" would send people looking for the wrong fix.
  if (!window.isSecureContext) return 'Needs HTTPS';
  if (!('Notification' in window)) {
    // iOS Safari has no notifications in a normal tab, only once the
    // page is added to the home screen and opened from there.
    const ios = /iPad|iPhone|iPod/.test(navigator.userAgent)
      || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    return ios ? 'Add to Home Screen first' : 'Not supported here';
  }
  if (Notification.permission === 'denied') return 'Blocked in browser settings';
  return '';
}

export function updateNotifToggle() {
  const toggle = document.getElementById('notifToggle');
  const blocker = notificationsBlocker();
  const on = notificationsOn();
  toggle.setAttribute('aria-checked', on ? 'true' : 'false');
  toggle.disabled = Boolean(blocker);
  document.getElementById('notifNote').textContent = blocker;
}

async function toggleNotifications() {
  if (notificationsBlocker()) return;
  // Go by what the switch shows, which is what the click meant.
  if (document.getElementById('notifToggle').getAttribute('aria-checked') === 'true') {
    setNotificationsWanted(false);
  } else {
    // Browsers require this to be triggered by a direct user gesture
    // (this click). It resolves straight away if already granted.
    const permission = await Notification.requestPermission();
    if (permission === 'granted') setNotificationsWanted(true);
  }
  updateNotifToggle();
  await syncPushSubscription();
}

async function notifyCraftDone(id, itemName, icon, status) {
  if (!notificationsOn()) return;
  const what = itemName ? nameText(itemName) : 'A pinned craft';
  const [title, body] = status === 'incomplete'
    ? ['Craft stopped', what + ' stopped before finishing (cancelled or interrupted).']
    : ['Craft finished', what + ' is done crafting.'];
  const options = {
    body,
    tag: 'craft-completion-' + id,
    // Same image as the server's push (gcm/icons.py), so either one looks alike.
    icon: icon
      ? `/icons?path=${encodeURIComponent(icon)}&notification=1`
      : '/static/icons/icon-192.png',
  };
  try {
    const registration = await swRegistration;
    if (registration) {
      await registration.showNotification(title, options);
    } else {
      new Notification(title, options);
    }
  } catch (e) {
    // ignore - some browsers throw if called outside a gesture in odd states
  }
}

let craftsEtag = null;

// Fetches /api/crafts unless it's unchanged since the last fetch (the
// server's ETag, sent back by hand: with cache 'no-store' the browser
// leaves the 304 to us instead of answering it from its cache). True
// when lastData is new.
async function fetchCrafts() {
  const res = await pollFetch('/api/crafts', {
    cache: 'no-store',
    headers: craftsEtag ? { 'If-None-Match': craftsEtag } : {},
  });
  if (res.status === 304) return false;
  if (!res.ok) throw new Error(`crafts: ${res.status}`);
  const data = await res.json();
  craftsEtag = res.headers.get('ETag');
  lastData = data;
  lastFetchAt = Date.now();
  setCraftOptionsSupport(data.request_options);
  return true;
}

// Everything on the tab, every 3s: pins, completions (which fire the
// in-page notifications) and the history below the cards.
export async function refresh() {
  try {
    const craftsPromise = fetchCrafts();
    await refreshPinsAndCompletions();
    await craftsPromise;
    if (lastData) render(lastData);
    tickSourceLine();
    refreshCraftHistory();
    refreshCraftStats();
  } catch (e) {
    document.getElementById('sourceLine').textContent = 'Could not reach server.';
  }
}

// Just the cards, every second in between: a game report shows up
// within a second of arriving, and an unchanged one costs an empty 304.
// main.js runs it with pollEvery, one at a time.
export async function pollCrafts() {
  try {
    if (await fetchCrafts()) {
      render(lastData);
      tickSourceLine();
    }
  } catch (e) {
    // refresh() reports an unreachable server
  }
}

// The data's age now: the server's, as of the response that carried
// it, counted on locally - a 304 doesn't send a newer one.
function dataAge() {
  if (!lastData || lastData.age_seconds == null) return null;
  return lastData.age_seconds + (lastFetchAt != null ? (Date.now() - lastFetchAt) / 1000 : 0);
}

// No craft_monitor.lua has ever reported to this server: the page says
// to connect one, rather than that the game has gone quiet.
function neverReported(data) {
  return !data.source && data.ever_reported === false;
}

function isStale() {
  if (neverReported(lastData)) return false;
  const age = dataAge();
  if (age == null) return true;
  return age > (lastData.stale_after_seconds ?? 30);
}

// Ticks the "updated Xs ago" text every second using elapsed
// client-side time, independent of the data polls - otherwise the
// display only advances once every 3s (whenever refresh() happens to
// run) and visibly jumps instead of counting smoothly.
export function tickSourceLine() {
  const sourceLine = document.getElementById('sourceLine');
  if (!lastData) return;
  if (!lastData.source) {
    sourceLine.textContent = 'Waiting for data from the game...';
    return;
  }
  document.getElementById('staleBanner').classList.toggle('show', isStale());
  const age = dataAge();
  const ageDisplay = age != null ? Math.round(age) : '?';
  sourceLine.textContent = `Updated ${ageDisplay}s ago`;
}

// The parts after "41% · 0/1 steps done": "running 12m 05s" - how
// long the job has run (at least, for one already running when the
// server started) - and, once its pace is known, the server's guess at
// the rest, "~25m 00s left". Padded, since they tick every redraw.
function jobTiming(job) {
  if (job.running_seconds == null) return [];
  const age = dataAge() ?? 0;
  const elapsed = formatDuration(job.running_seconds + age, { pad: true });
  const parts = [`running ${job.started_known ? '' : '&ge;'}${escapeHtml(elapsed)}`];
  if (job.eta_seconds != null) {
    const basis = job.eta_basis === 'history'
      ? 'From how long earlier crafts of this item took from this far along. Busier machines than then make it longer.'
      : 'If the rest of the job goes at its pace of the last 10 minutes. Its last steps are often its slowest, so this tends to come out short.';
    parts.push(`<span class="job-eta" title="${basis}">~${escapeHtml(formatDuration(Math.max(0, job.eta_seconds - age), { pad: true }))} left</span>`);
  }
  return parts;
}

// The line under a job's progress bar. Each part is kept whole, so a
// card too narrow for the line breaks it between parts, not mid-part.
function progressLabel(job) {
  const parts = [
    `${escapeHtml(job.progress_percent)}%`,
    `${escapeHtml(job.steps_done ?? '?')}/${escapeHtml(job.steps_total ?? '?')} steps done`,
    ...jobTiming(job),
  ];
  return parts.map((p, i) => `<span class="progress-part">${p}${i < parts.length - 1 ? ' &middot;' : ''}</span>`).join(' ');
}

function renderCard(job) {
  // Progress/ingredients/title all gated on job.busy, not just on
  // whether the underlying fields happen to be present - AE2 can
  // report busy=false for a poll while progress_percent/pending/
  // stored/final_output still briefly hold the previous job's data
  // (a transient internal-buffer lag on AE2's side, confirmed NOT a
  // real "still working" signal - it self-corrects within one poll,
  // unlike a genuinely suspended job which would stay that way).
  // Showing any of that on a card already labeled IDLE is actively
  // misleading regardless of why the stale data is there, so all
  // three are tied to the same busy flag used for grouping instead
  // of being decided independently per-field.
  const hasProgress = job.busy && job.progress_percent != null;
  const progressBar = hasProgress ? `
    <div class="progress-track"><div class="progress-fill" data-id="job:${escapeHtml(job.started_at)}" data-progress="${escapeHtml(job.progress_percent)}"></div></div>
    <div class="progress-label">${progressLabel(job)}</div>
  ` : '';

  const itemCount = job.busy ? ingredientCount(job) : 0;
  const isPinned = pinnedCpus.has(job.name);
  const canPin = job.busy || isPinned;  // pinning only ever makes sense for a busy CPU

  const title = job.busy
    ? (job.final_output
        ? `${job.final_output_icon ? `<img class="${iconClass('craft-icon', job.final_output_icon)}" src="${iconUrl(job.final_output_icon)}" alt="" loading="lazy" data-remove-on-error>` : ''}<span class="item-history-link"${job.final_output_internal ? ' tabindex="0" role="button"' : ''} data-mod="${escapeHtml(job.final_output_mod || '')}" data-internal="${escapeHtml(job.final_output_internal || '')}" data-damage="${job.final_output_damage != null ? job.final_output_damage : ''}" data-name="${escapeHtml(job.final_output)}" data-icon="${escapeHtml(job.final_output_icon || '')}">${escapeHtml(nameText(job.final_output))}</span>`
        : `<span class="craft-title-muted">${job.monitor_missing ? 'Unknown output' : 'Starting job…'}</span>`)
    : `<span class="craft-title-muted">Idle</span>`;
  // Only once the server is sure: a new job can report no output for a
  // poll or two even with a Crafting Monitor on its CPU.
  const monitorHint = job.busy && !job.final_output && job.monitor_missing
    ? `<div class="monitor-hint">No Crafting Monitor on this CPU: <a href="${MONITOR_DOCS_URL}" target="_blank" rel="noopener">add one</a> to see what it's making.</div>`
    : '';
  // Busy or idle shows by which section the card is in; a job a
  // keep-in-stock target (stock.js) started says so next to the CPU.
  const autoBadge = job.busy && job.auto
    ? '<span class="badge auto" title="Started to keep this item in stock">AUTO</span>'
    : '';

  const ingredientsBlock = (job.busy && itemCount > 0)
    ? `<button class="ingredients-btn" data-action="open-ingredients" data-cpu="${escapeHtml(job.name)}">Ingredients (${itemCount})</button>`
    : '';

  const pinTitle = isPinned ? 'Unpin' : (canPin ? 'Pin - notify me when this finishes' : 'Only a busy CPU can be pinned');
  // Pins are per-user, so there is nothing to pin to while signed out.
  const pinBtn = AUTH_USER
    ? `<button class="pin-btn ${isPinned ? 'pinned' : ''}" ${canPin ? '' : 'disabled'} data-action="toggle-pin" data-cpu="${escapeHtml(job.name)}" title="${pinTitle}">${PIN_ICON}</button>`
    : '';

  const isCancelPending = pendingCancelCpus.has(job.name);
  const cancelBtn = (job.busy && isOperator())
    ? `<button class="cancel-btn${isCancelPending ? ' pending' : ''}" ${isCancelPending ? 'disabled' : ''} data-action="cancel-craft" data-cpu="${escapeHtml(job.name)}" title="${isCancelPending ? 'Cancelling…' : 'Cancel this craft'}">&times;</button>`
    : '';

  return `
    <div class="card${isLinkedJob(job) ? ' linked' : ''}" data-id="cpu:${escapeHtml(job.name || '')}">
      <div class="card-top">
        <span class="card-cpu">CPU ${escapeHtml(job.name || '?')}</span>${job.auto_named ? AUTO_NAME_MARK : ''}
        ${autoBadge}
        <div class="head-right">
          ${pinBtn}
          ${cancelBtn}
        </div>
      </div>
      <div class="card-head">
        <div class="card-head-main">
          <div class="craft-title">${title}</div>
          <div class="cpu-id">storage ${job.storage ?? '?'} &middot; coprocessors ${job.coprocessors ?? '?'}</div>
          ${monitorHint}
        </div>
      </div>
      ${progressBar}
      ${ingredientsBlock}
    </div>
  `;
}

function renderCompletedCard(entry) {
  const icon = entry.icon
    ? `<img class="${iconClass('craft-icon', entry.icon)}" src="${iconUrl(entry.icon)}" alt="" loading="lazy" data-remove-on-error>`
    : '';
  // Deliberately item-first, no CPU reference - which CPU happened to
  // run this is irrelevant to what you're acknowledging.
  const title = entry.itemName ? escapeHtml(nameText(entry.itemName)) : 'Unknown item';
  const statusBadge = entry.status === 'incomplete'
    ? '<span class="status-badge incomplete">Incomplete</span>'
    : '';
  return `
    <div class="card completed-card" data-id="done:${escapeHtml(entry.id)}">
      <div class="card-head">
        <div class="card-head-main">
          <div class="craft-title">${icon}<span>${title}</span></div>
          <div class="cpu-id">Finished ${formatRelativeTime(entry.finishedAt)}${statusBadge}</div>
        </div>
        <button class="ack-btn" data-action="acknowledge" data-completion-id="${escapeHtml(entry.id)}" title="Acknowledge">&#10003;</button>
      </div>
    </div>
  `;
}

export function render(data) {
  const banner = document.getElementById('staleBanner');
  banner.classList.toggle('show', isStale());

  const root = document.getElementById('root');
  // Whether the Idle CPUs section is open, from the page itself: the
  // markup below sets it, and the redraw would undo a click otherwise.
  // Read before any redraw, including the one with no CPUs at all, which
  // drops the section.
  const shownIdle = root.querySelector('details.idle-group');
  if (shownIdle) idleSectionOpen = shownIdle.open;
  const jobs = data.jobs || [];
  setTabBadge('crafts', craftsBadge(jobs, completedPins));

  // Note: no busy->idle transition detection here anymore - the
  // server does that now (see _process_craft_transitions in app.py),
  // which is what lets a completion that happens while every browser
  // tab is closed still get caught, and lets each user have their
  // own independent pins rather than one shared list. This function
  // just renders whatever pinnedCpus/completedPins refreshPinsAndCompletions()
  // last fetched.

  // Sorted newest-first so the most recently finished thing is the
  // first thing you see.
  const sortedCompleted = completedPins.slice().sort((a, b) => b.finishedAt - a.finishedAt);
  const completedSection = sortedCompleted.length > 0 ? `
    <section class="group" data-id="finished">
      <div class="group-heading completed-heading">
        <span>&#10003; Finished (${sortedCompleted.length})</span>
        <button class="ack-all-btn" data-action="acknowledge-all">Acknowledge all</button>
      </div>
      <div class="grid">${sortedCompleted.map(renderCompletedCard).join('')}</div>
    </section>
  ` : '';

  if (jobs.length === 0) {
    updateHtml(root, completedSection + (neverReported(data)
      ? connectNoteHtml('No crafting CPUs reported yet - is craft_monitor.lua running on a computer?')
      : '<div class="empty">No crafting CPUs reported yet.</div>'));
    refreshIngredientsModal(data);
    return;
  }

  const pinnedJobs = jobs.filter(j => pinnedCpus.has(j.name));
  const unpinned = jobs.filter(j => !pinnedCpus.has(j.name));
  const activeJobs = unpinned.filter(j => j.busy);
  const idleJobs = unpinned.filter(j => !j.busy);

  const pinnedSection = pinnedJobs.length > 0 ? `
    <section class="group" data-id="pinned">
      <div class="group-heading">${PIN_ICON} Pinned (${pinnedJobs.length})</div>
      <div class="grid">${pinnedJobs.map(renderCard).join('')}</div>
    </section>
  ` : '';

  const activeSection = activeJobs.length > 0 ? `
    <section class="group" data-id="active">
      <div class="group-heading">Active (${activeJobs.length})</div>
      <div class="grid">${activeJobs.map(renderCard).join('')}</div>
    </section>
  ` : (pinnedJobs.length === 0 ? `<div class="empty">No CPUs currently crafting.</div>` : '');

  const idleSection = idleJobs.length > 0 ? `
    <details class="idle-group" data-id="idle" ${idleSectionOpen ? 'open' : ''}>
      <summary>Idle CPUs (${idleJobs.length})</summary>
      <div class="grid">${idleJobs.map(renderCard).join('')}</div>
    </details>
  ` : '';

  updateHtml(root, completedSection + pinnedSection + activeSection + idleSection);
  // Widths are set through the DOM rather than an inline style attribute in
  // the markup, which the Content-Security-Policy blocks. Done in the
  // same task as the redraw: a new bar's first computed width is already
  // right, so it doesn't animate in from 0, while a bar the redraw kept
  // slides on to the new one. Each bar is keyed by its job (started_at),
  // so a new job on the same CPU gets a new bar instead of sliding.
  for (const bar of root.querySelectorAll('.progress-fill[data-progress]')) {
    bar.style.width = `${Number(bar.dataset.progress)}%`;
  }
  refreshIngredientsModal(data);
  afterCraftsRender(data);
}
