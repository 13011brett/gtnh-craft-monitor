// Craft request and cancel modals, pending craft requests.

import { evaluateAmountExpression, MAX_CRAFT_AMOUNT, TOO_MANY_TEXT } from './amount.js';
import { AUTH_USER, closeAdminUsersModal, isOperator, closeBackupsModal, closeSettingsMenu, expireAuthentication } from './auth.js';
import { craftOptions, requestOptionsText, resetCraftOptions } from './craft-options.js';
import { closeCraftPlan, openCraftPlan, updateCraftPlanAmount } from './craft-plan.js';
import { nameText } from './description.js';
import { lastData, render } from './crafts.js';
import { closeAgentsModal } from './agents.js';
import { closeGameDataModal } from './gamedata.js';
import { closeItemHistory } from './history.js';
import { closeIngredientsModal } from './ingredients.js';
import { closeKit, kitOpen } from './multiblock.js';
import { addToBatch, batchOpen, closeBatch } from './batch.js';
import { networkItemKey } from './network.js';
import { closeRecipeViewer, recipeViewerOpen } from './recipe-viewer.js';
import { closeRecipeCheck } from './recipe-check.js';
import { closeWebhooksModal } from './webhooks.js';
import { closeAssistantModal } from './assistant.js';
import { delegateActions, escapeHtml, iconClass, iconUrl, onBackdropClick, pollFetch, updateHtml } from './util.js';

// ---------- Craft request modal ----------
let craftRequestTarget = null;

export function openCraftRequestModal(it) {
  craftRequestTarget = it;
  document.getElementById('craftRequestName').textContent =
    nameText(it.name || '?') + (it.variant_name ? ' (' + nameText(it.variant_name) + ')' : '');
  const iconEl = document.getElementById('craftRequestIcon');
  if (it.icon) {
    iconEl.src = iconUrl(it.icon);
    iconEl.className = iconClass('modal-icon', it.icon);
    iconEl.style.display = '';
  } else {
    iconEl.style.display = 'none';
  }
  const amountInput = document.getElementById('craftRequestAmount');
  amountInput.value = 1;
  document.getElementById('craftRequestAmountPreview').style.display = 'none';
  const errorEl = document.getElementById('craftRequestError');
  errorEl.style.display = 'none';
  const btn = document.getElementById('craftRequestSubmitBtn');
  btn.disabled = false;
  btn.textContent = 'Request';
  // Not an NBT variant: a batch's kit pattern can't carry NBT.
  const batchBtn = document.getElementById('craftRequestBatchBtn');
  batchBtn.hidden = !isOperator() || !!it.variant || !['item', 'fluid'].includes(it.kind || 'item');
  batchBtn.disabled = false;
  resetCraftOptions();
  document.getElementById('craftRequestModal').style.display = 'flex';
  // Ready to type the amount over the 1. Not on touch devices, where
  // the on-screen keyboard would cover the plan before it's asked for.
  if (!(window.matchMedia && window.matchMedia('(pointer: coarse)').matches)) {
    amountInput.focus();
    amountInput.select();
  }
  openCraftPlan(it, 1);
}

function closeCraftRequestModal() {
  document.getElementById('craftRequestModal').style.display = 'none';
  craftRequestTarget = null;
  closeCraftPlan();
}

// The plan follows the quantity box whenever it holds a valid amount.
function updateCraftPlanFromInput() {
  const result = evaluateAmountExpression(document.getElementById('craftRequestAmount').value.trim());
  if (result.ok) updateCraftPlanAmount(Math.round(result.value));
}

// `action` ({label, run}) adds a button that runs it and closes the toast;
// such a toast stays a little longer, to give time to reach it.
export function showToast(message, isError, action) {
  const container = document.getElementById('toastContainer');
  const el = document.createElement('div');
  el.className = 'toast' + (isError ? ' error' : '');
  el.textContent = message;
  if (action) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'toast-action';
    btn.textContent = action.label;
    btn.addEventListener('click', () => { el.remove(); action.run(); });
    el.append(' ', btn);
  }
  container.appendChild(el);
  setTimeout(() => el.remove(), action ? 8000 : 5000);
}

// ---------- Cancel craft ----------
let cancelConfirmTarget = null;  // cpu_name currently targeted by the confirm modal
let cancelConfirmOutput = null;  // what that CPU's job was making when the modal opened
let cancelConfirmStartedAt = null;  // and that job's started_at, which tells it from the next one
export const pendingCancelCpus = new Set();  // cpu_names with an in-flight
                                       // cancel request - drives the
                                       // spinner/disabled state on
                                       // that specific card

export function openCancelConfirmModal(cpuName) {
  cancelConfirmTarget = cpuName;
  // Sent with the cancel so the server refuses it if the CPU has moved
  // on to another job since - see "A cancel names the job" in CONTEXT.md.
  const job = lastData && lastData.jobs.find((j) => j.name === cpuName);
  cancelConfirmOutput = job && job.final_output_internal
    ? {
        mod: job.final_output_mod ?? null,
        internal: job.final_output_internal,
        damage: job.final_output_damage ?? null,
      }
    : null;
  cancelConfirmStartedAt = job && job.started_at != null ? job.started_at : null;
  // Which job, so a cancel on the wrong card is caught here: what it's
  // making, and how far along.
  const name = job && job.final_output ? nameText(job.final_output) : null;
  document.getElementById('cancelConfirmTitle').textContent = name ? `Cancel ${name}?` : 'Cancel this craft?';
  const icon = document.getElementById('cancelConfirmIcon');
  icon.hidden = !(name && job.final_output_icon);
  if (!icon.hidden) {
    icon.src = iconUrl(job.final_output_icon);
    icon.className = iconClass('modal-icon', job.final_output_icon);
  }
  const progress = job && job.progress_percent != null ? ` · ${Math.round(job.progress_percent)}% done` : '';
  document.getElementById('cancelConfirmSub').textContent = 'CPU ' + cpuName + progress;
  const errorEl = document.getElementById('cancelConfirmError');
  errorEl.style.display = 'none';
  const btn = document.getElementById('cancelConfirmSubmitBtn');
  btn.disabled = false;
  btn.textContent = 'Cancel craft';
  document.getElementById('cancelConfirmModal').style.display = 'flex';
}

function closeCancelConfirmModal() {
  document.getElementById('cancelConfirmModal').style.display = 'none';
  cancelConfirmTarget = null;
  cancelConfirmOutput = null;
  cancelConfirmStartedAt = null;
}

async function submitCancelConfirm() {
  if (!cancelConfirmTarget) return;
  const cpuName = cancelConfirmTarget;
  const errorEl = document.getElementById('cancelConfirmError');
  errorEl.style.display = 'none';

  if (!AUTH_USER) {
    errorEl.textContent = 'Sign in before cancelling a craft.';
    errorEl.style.display = 'block';
    return;
  }

  const btn = document.getElementById('cancelConfirmSubmitBtn');
  btn.disabled = true;
  btn.textContent = 'Cancelling…';

  try {
    const res = await fetch('/api/craft/cancel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        cpu_name: cpuName, expected_output: cancelConfirmOutput, expected_started_at: cancelConfirmStartedAt,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      errorEl.textContent = data.error || 'Cancel request failed.';
      errorEl.style.display = 'block';
      btn.disabled = false;
      btn.textContent = 'Cancel craft';
      return;
    }
    closeCancelConfirmModal();
    pendingCancelCpus.add(cpuName);
    if (lastData) render(lastData);  // show the spinner state on the card right away
    pollCancelResult(data.id, cpuName);
  } catch (e) {
    errorEl.textContent = 'Could not reach server.';
    errorEl.style.display = 'block';
    btn.disabled = false;
    btn.textContent = 'Cancel craft';
  }
}

// cancel() resolves synchronously on Lua's side (confirmed from
// source) - the only latency here is Lua's own poll interval picking
// the request up, so this should resolve within a couple seconds in
// practice. Still bounded (~15s) rather than polling forever, in
// case craft_monitor.lua isn't running or the network hiccups.
async function pollCancelResult(id, cpuName, attemptsLeft) {
  if (attemptsLeft === undefined) attemptsLeft = 15;
  try {
    const res = await pollFetch('/api/craft/cancel/' + id);
    const data = await res.json();
    if (data.status === 'resolved') {
      pendingCancelCpus.delete(cpuName);
      if (data.success) {
        showToast('Craft cancelled - items returned to the network.');
      } else {
        showToast(data.reason || 'Could not cancel - it may have already finished.', true);
      }
      if (lastData) render(lastData);
      return;
    }
  } catch (e) {
    // keep trying until attempts run out
  }
  if (attemptsLeft > 1) {
    setTimeout(() => pollCancelResult(id, cpuName, attemptsLeft - 1), 1000);
  } else {
    pendingCancelCpus.delete(cpuName);
    showToast('No response from the game - check in-game, or try again.', true);
    if (lastData) render(lastData);
  }
}

// Shows "= 68,000,000" below the field, but ONLY when it would tell
// the user something they don't already know from looking at their
// own typed text - a bare "500" evaluating to 500 shows nothing;
// "10k" or "4+3*2" does, since those resolve to something visibly
// different from what's on screen. This single rule naturally
// covers metric prefixes, math expressions, AND a bare decimal like
// "4.5" (which rounds to something that isn't "4.5") without
// needing to separately enumerate "does it contain +/-/*// or k/m/b".
function updateCraftRequestAmountPreview() {
  const input = document.getElementById('craftRequestAmount');
  const previewEl = document.getElementById('craftRequestAmountPreview');
  const raw = input.value.trim();

  if (!raw) {
    previewEl.style.display = 'none';
    return;
  }

  const result = evaluateAmountExpression(raw);
  if (!result.ok) {
    // Only flash an error state for something that actually LOOKS
    // like an attempted expression (has an operator/paren) - a
    // single number still being typed (e.g. a lone "4." mid-decimal)
    // shouldn't show a scary error for a normal, incomplete keystroke.
    if (/[+\-*/()]/.test(raw)) {
      previewEl.textContent = 'Invalid expression';
      previewEl.className = 'modal-amount-preview modal-amount-preview-error';
      previewEl.style.display = '';
    } else {
      previewEl.style.display = 'none';
    }
    return;
  }

  const rounded = Math.round(result.value);
  if (String(rounded) === raw) {
    previewEl.style.display = 'none';
    return;
  }
  previewEl.textContent = '= ' + rounded.toLocaleString();
  previewEl.className = 'modal-amount-preview';
  previewEl.style.display = '';
}

async function submitCraftRequest() {
  if (!craftRequestTarget) return;
  const errorEl = document.getElementById('craftRequestError');
  errorEl.style.display = 'none';

  const evaluated = evaluateAmountExpression(document.getElementById('craftRequestAmount').value);
  const amount = evaluated.ok ? Math.round(evaluated.value) : null;
  if (!evaluated.ok || !amount || amount <= 0 || amount > MAX_CRAFT_AMOUNT) {
    errorEl.textContent = !evaluated.ok
      ? 'Invalid expression: ' + evaluated.error
      : amount > MAX_CRAFT_AMOUNT ? TOO_MANY_TEXT
        : 'Enter a quantity of at least 1 (e.g. 500, 10k, or 4+3*2 on desktop).';
    errorEl.style.display = 'block';
    return;
  }

  if (!AUTH_USER) {
    errorEl.textContent = 'Sign in before requesting a craft.';
    errorEl.style.display = 'block';
    return;
  }

  const btn = document.getElementById('craftRequestSubmitBtn');
  btn.disabled = true;
  btn.textContent = 'Submitting…';

  try {
    const res = await fetch('/api/craft/request', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        label: craftRequestTarget.name,
        mod: craftRequestTarget.mod,
        internal: craftRequestTarget.internal,
        damage: craftRequestTarget.damage,
        amount: amount,
        kind: craftRequestTarget.kind || 'item',
        variant: craftRequestTarget.variant || null,
        variant_name: craftRequestTarget.variant_name || null,
        ...craftOptions(),
      }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      errorEl.textContent = err.error || 'Request failed.';
      errorEl.style.display = 'block';
      btn.disabled = false;
      btn.textContent = 'Request';
      return;
    }
    closeCraftRequestModal();
    fetchCraftRequests();  // show it in the pending list immediately,
                            // not on the next automatic poll
  } catch (e) {
    errorEl.textContent = 'Could not reach server.';
    errorEl.style.display = 'block';
    btn.disabled = false;
    btn.textContent = 'Request';
  }
}

// The dialog's item and amount, into the batch (batch.js) rather than
// requested now.
async function addCraftToBatch() {
  const it = craftRequestTarget;
  if (!it) return;
  const errorEl = document.getElementById('craftRequestError');
  const evaluated = evaluateAmountExpression(document.getElementById('craftRequestAmount').value);
  const amount = evaluated.ok ? Math.round(evaluated.value) : null;
  if (!amount || amount <= 0 || amount > MAX_CRAFT_AMOUNT) {
    errorEl.textContent = amount > MAX_CRAFT_AMOUNT ? TOO_MANY_TEXT : 'Enter a quantity of at least 1 to add to the batch.';
    errorEl.style.display = 'block';
    return;
  }
  const btn = document.getElementById('craftRequestBatchBtn');
  btn.disabled = true;
  const added = await addToBatch([{
    key: networkItemKey(it.mod, it.internal, it.damage, it.kind),
    amount,
    name: nameText(it.name || it.internal),
  }], nameText(it.name || it.internal));
  if (craftRequestTarget !== it) return;
  btn.disabled = false;
  if (added) closeCraftRequestModal();
}

// ---------- Pending craft requests ----------
let craftRequests = [];

export async function fetchCraftRequests() {
  const user = AUTH_USER;
  if (!user) {
    craftRequests = [];
    renderCraftRequests();
    return;
  }
  try {
    const res = await pollFetch('/api/craft/requests');
    if (res.status === 401) { expireAuthentication(user); return; }
    if (!res.ok) return;
    const data = await res.json();
    if (AUTH_USER !== user) return;
    craftRequests = data.requests || [];
    renderCraftRequests();
  } catch (e) {
    // leave whatever's currently shown in place, just skip this tick
  }
}

function renderCraftRequests() {
  const el = document.getElementById('craftRequestsSection');
  if (craftRequests.length === 0) {
    el.innerHTML = '';
    return;
  }
  updateHtml(el, craftRequests.map(r => {
    const icon = r.icon
      ? `<img class="${iconClass('craft-request-icon', r.icon)}" src="${iconUrl(r.icon)}" alt="" loading="lazy" data-remove-on-error>`
      : '';
    const isFailed = r.status === 'failed';
    const statusText = isFailed
      ? escapeHtml(r.reason || 'Request failed')
      : 'Waiting for acknowledgement…';
    const options = requestOptionsText(r);
    const dismissBtn = isFailed
      ? `<button class="craft-request-dismiss" data-action="dismiss-request" data-request-id="${escapeHtml(r.id)}" title="Dismiss">&times;</button>`
      : '';
    return `
      <div class="craft-request-card${isFailed ? ' failed' : ''}" data-id="${escapeHtml(r.id)}">
        ${icon}
        <div class="craft-request-info">
          <div class="craft-request-name">${escapeHtml(nameText(r.label))}${r.variant_name ? ' (' + escapeHtml(nameText(r.variant_name)) + ')' : ''} ×${r.amount}${options ? ` <span class="craft-request-options">${options}</span>` : ''}</div>
          <div class="craft-request-status${isFailed ? ' failed' : ''}">${statusText}</div>
        </div>
        ${dismissBtn}
      </div>
    `;
  }).join(''));
}

export function setupCraftDialogActions() {
  // Same fix as the img[src^="/icons?"] CSS rule in app.css, for browsers
  // (Android Chrome among them) where -webkit-touch-callout alone
  // doesn't suppress the native long-press "save/copy image" menu -
  // this covers those by directly blocking the contextmenu event
  // itself, which is what that menu actually fires through on a
  // touch-and-hold, not just a real right-click. Delegated on
  // document rather than attached per-icon, since icons are rebuilt
  // wholesale on every render (search, sort, the 3s poll) - per-
  // element listeners would just be discarded each time anyway.
  document.addEventListener('contextmenu', (e) => {
    if (e.target.closest('img[src^="/icons?"]')) {
      e.preventDefault();
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (document.getElementById('settingsMenu').style.display !== 'none') {
        closeSettingsMenu();
      } else if (recipeViewerOpen()) {
        closeRecipeViewer();
      } else if (document.getElementById('craftRequestModal').style.display !== 'none') {
        closeCraftRequestModal();
      } else if (document.getElementById('cancelConfirmModal').style.display !== 'none') {
        closeCancelConfirmModal();
      } else if (kitOpen()) {
        // Before the item dialog it's opened over.
        closeKit();
      } else if (batchOpen()) {
        closeBatch();
      } else if (document.getElementById('itemHistoryModal').style.display !== 'none') {
        closeItemHistory();
      } else if (document.getElementById('ingredientsModal').style.display !== 'none') {
        closeIngredientsModal();
      } else if (document.getElementById('adminUsersModal').style.display !== 'none') {
        closeAdminUsersModal();
      } else if (document.getElementById('backupsModal').style.display !== 'none') {
        closeBackupsModal();
      } else if (document.getElementById('webhooksModal').style.display !== 'none') {
        closeWebhooksModal();
      } else if (document.getElementById('assistantModal').style.display !== 'none') {
        closeAssistantModal();
      } else if (document.getElementById('recipeCheckModal').style.display !== 'none') {
        // Before the Game data dialog it's opened over.
        closeRecipeCheck();
      } else if (document.getElementById('gamedataModal').style.display !== 'none') {
        closeGameDataModal();
      } else if (document.getElementById('agentsModal').style.display !== 'none') {
        closeAgentsModal();
      }
    } else if (e.key === 'Enter') {
      // Only the craft-request modal - cancelConfirm's primary action
      // is destructive, so Enter shouldn't accidentally trigger it,
      // and itemHistory has no single "submit" action to speak of.
      // On a button (an option, Cancel) or a fold, Enter presses that.
      if (e.target.closest('button, summary')) return;
      if (document.getElementById('craftRequestModal').style.display !== 'none') {
        e.preventDefault();
        submitCraftRequest();
      }
    }
  });

  document.getElementById('craftRequestAmount').addEventListener('input', updateCraftRequestAmountPreview);
  document.getElementById('craftRequestAmount').addEventListener('input', updateCraftPlanFromInput);
  delegateActions(document, {
    'close-craft-request': () => closeCraftRequestModal(),
    'submit-craft-request': () => submitCraftRequest(),
    'craft-add-to-batch': () => addCraftToBatch(),
    'close-cancel-confirm': () => closeCancelConfirmModal(),
    'submit-cancel': () => submitCancelConfirm(),
  });
  onBackdropClick('craftRequestModal', closeCraftRequestModal);
  onBackdropClick('cancelConfirmModal', closeCancelConfirmModal);
}

export function setupCraftRequestActions() {
  delegateActions(document.getElementById('craftRequestsSection'), {
    'dismiss-request': (el) => dismissCraftRequest(el.dataset.requestId),
  });
}

async function dismissCraftRequest(id) {
  try {
    await fetch(`/api/craft/requests/${id}/dismiss`, { method: 'POST' });
  } catch (e) { /* ignore */ }
  fetchCraftRequests();
}

// Metric-prefix amounts (10k, 1.5m) only make sense with a real
// keyboard - on a touch device, the native numeric keypad a
// type="number" input pops up is better UX than free text entry
// would be, so this leaves it alone there and only switches to
// text (allowing the 'k'/'m'/'b' suffix) on a fine-pointer/desktop
// device. inputmode="decimal" keeps a numeric-leaning virtual
// keyboard on any touch device that DOES end up with the text
// input somehow (a hybrid device with a mouse, say), rather than
// the full alphabetic keyboard a bare type="text" would invite.
export function setupAmountInputForDevice() {
  const isDesktop = !(window.matchMedia && window.matchMedia('(pointer: coarse)').matches);
  if (!isDesktop) return;
  const input = document.getElementById('craftRequestAmount');
  input.type = 'text';
  input.setAttribute('inputmode', 'decimal');
  input.title = 'Accepts metric shorthand, e.g. 10k or 1.5m';
}
