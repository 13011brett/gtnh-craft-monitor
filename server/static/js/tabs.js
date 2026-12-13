// Tab switching and URL <-> tab mapping.

import { fetchCraftRequests } from './craft-actions.js';
import { lastData } from './crafts.js';
import {
  hideItemHistory,
  NETWORK_ITEM_PATH_PREFIX,
  openItemHistory,
  parseItemUrlPath,
  setPendingItemFromUrl,
  tryOpenItemFromUrl,
} from './history.js';
import { hideIngredientsModal, ingredientsCpu, openIngredientsModal } from './ingredients.js';
import { clearJobLink, readJobLinkFromUrl } from './job-link.js';
import { fetchMeteors } from './meteor.js';
import { fetchNetwork, fetchNetworkPins, tickNetworkSourceLine } from './network.js';
import { setPageView } from './page-title.js';
import { fetchPower, powerMachineFromUrl, powerPath, tickPowerSourceLine } from './power.js';
import { hideRecipeViewer, restoreRecipeViewer } from './recipe-viewer.js';
import { fetchStockRules } from './stock.js';
import { delegateActions, pollEvery } from './util.js';

// ---------- Tabs ----------
export let activeTab = 'crafts';
let powerInterval = null;
let powerTickInterval = null;
let networkInterval = null;
let networkTickInterval = null;
let craftRequestsInterval = null;
let meteorInterval = null;

const TAB_NAMES = { crafts: 'Crafts', power: 'Power', network: 'Network', meteors: 'Meteors' };

export function pathToTab(path) {
  if (path === '/power') return 'power';
  if (path === '/meteors') return 'meteors';
  if (path === '/recipes' || path === '/network' || path.startsWith(NETWORK_ITEM_PATH_PREFIX)) return 'network';
  return 'crafts';  // '/', '/crafts', or anything unrecognized
}

function tabToPath(tab) {
  if (tab === 'power') return powerPath();
  if (tab === 'network') return '/network';
  if (tab === 'meteors') return '/meteors';
  return '/crafts';
}

export function switchTab(tab, pushUrl) {
  if (pushUrl === undefined) pushUrl = true;
  // A dialog belongs to the tab it was opened over.
  if (tab !== activeTab) {
    hideItemHistory();
    hideIngredientsModal();
    hideRecipeViewer();
  }
  if (pushUrl) hideRecipeViewer();
  activeTab = tab;
  setPageView('tab', TAB_NAMES[tab]);
  document.getElementById('tabBtnCrafts').classList.toggle('active', tab === 'crafts');
  document.getElementById('tabBtnPower').classList.toggle('active', tab === 'power');
  document.getElementById('tabBtnNetwork').classList.toggle('active', tab === 'network');
  document.getElementById('tabBtnMeteors').classList.toggle('active', tab === 'meteors');
  document.getElementById('craftsTab').style.display = tab === 'crafts' ? '' : 'none';
  document.getElementById('powerTab').style.display = tab === 'power' ? '' : 'none';
  document.getElementById('networkTab').style.display = tab === 'network' ? '' : 'none';
  document.getElementById('meteorsTab').style.display = tab === 'meteors' ? '' : 'none';

  if (pushUrl) {
    clearJobLink();  // a tab clicked: the link's URL is left behind
    history.pushState({ view: tab }, '', tabToPath(tab));
  }

  if (tab === 'power') {
    fetchPower();
    if (!powerInterval) powerInterval = pollEvery(fetchPower, 15000);
    if (!powerTickInterval) powerTickInterval = setInterval(tickPowerSourceLine, 1000);
  } else {
    if (powerInterval) { clearInterval(powerInterval); powerInterval = null; }
    if (powerTickInterval) { clearInterval(powerTickInterval); powerTickInterval = null; }
  }

  if (tab === 'meteors') {
    fetchMeteors();
    if (!meteorInterval) meteorInterval = pollEvery(fetchMeteors, 5000);
  } else if (meteorInterval) {
    clearInterval(meteorInterval);
    meteorInterval = null;
  }

  if (tab === 'network') {
    fetchNetwork();
    fetchNetworkPins();
    fetchStockRules();
    // A full scan takes up to 10 minutes and this data doesn't change
    // fast - no point polling anywhere near as often as crafts/power.
    // Stock rules only change with a scan (or an auto-craft's answer);
    // main.js polls them on every tab, for the tab badge.
    if (!networkInterval) networkInterval = pollEvery(fetchNetwork, 60000);
    if (!networkTickInterval) networkTickInterval = setInterval(tickNetworkSourceLine, 1000);
    // Craft requests are the opposite - they should resolve within
    // seconds, matching craft_monitor.lua's own ~1.5s request-polling
    // loop, so this polls much faster than the network snapshot does.
    fetchCraftRequests();
    if (!craftRequestsInterval) craftRequestsInterval = pollEvery(fetchCraftRequests, 2000);
  } else {
    if (networkInterval) { clearInterval(networkInterval); networkInterval = null; }
    if (networkTickInterval) { clearInterval(networkTickInterval); networkTickInterval = null; }
    if (craftRequestsInterval) { clearInterval(craftRequestsInterval); craftRequestsInterval = null; }
  }
}

// A tab the browser kept in the background has had its timers slowed to
// about once a minute - fetch the open tab's data straight away when it
// comes back rather than wait for them.
export function refreshActiveTab() {
  if (activeTab === 'power') fetchPower();
  if (activeTab === 'meteors') fetchMeteors();
  if (activeTab === 'network') {
    fetchNetwork();
    fetchCraftRequests();
  }
}

// Back or Forward landed on a history entry: show its tab and the
// dialogs it had open. An entry the page pushed says which (tab; cpu
// for the ingredients dialog; item for the item dialog, which may be
// over any tab); one it didn't - the page's first, or a link typed in -
// goes by the URL alone.
export function applyHistoryState(state) {
  state = state || {};
  const tab = state.tab || pathToTab(location.pathname);
  if (tab === 'power') powerMachineFromUrl();
  switchTab(tab, false);  // reacting to a nav that already happened - don't push another
  if (state.view !== 'ingredients') readJobLinkFromUrl();

  if (state.cpu) {
    if (ingredientsCpu() !== state.cpu) openIngredientsModal(state.cpu, lastData, false);
  } else {
    hideIngredientsModal();
  }

  if (state.view === 'recipes') {
    if (state.item) openItemHistory(state.item, false);
    else hideItemHistory();
    restoreRecipeViewer(state);
    return;
  }
  hideRecipeViewer();
  if (state.view === 'item' && state.item) {
    openItemHistory(state.item, false);
    return;
  }
  hideItemHistory();
  const parsed = (tab === 'network') ? parseItemUrlPath(location.pathname) : null;
  if (parsed) {
    setPendingItemFromUrl(parsed);
    tryOpenItemFromUrl();
  }
}

export function setupTabActions() {
  window.addEventListener('popstate', (e) => applyHistoryState(e.state));

  document.addEventListener('keydown', onSlashKey);
  delegateActions(document, {
    'switch-tab': (el) => {
      switchTab(el.dataset.tab);
      if (el.dataset.tab === 'network') focusNetworkSearch();
    },
  });
}

// "/" jumps to the network search from anywhere, as on many sites -
// unless the key is going into a text field or a dialog is open.
function onSlashKey(e) {
  if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
  const target = e.target;
  if (target.closest && target.closest('input, textarea, select, [contenteditable]')) return;
  const dialogOpen = [...document.querySelectorAll('.modal-overlay')].some(m => m.style.display !== 'none');
  if (dialogOpen) return;
  e.preventDefault();
  if (activeTab !== 'network') switchTab('network');
  const search = document.getElementById('networkSearch');
  search.focus();
  search.select();
}

// Clicking over to the network tab is almost always to look something
// up, so the search box takes the keyboard straight away. Not on touch
// devices, where focusing it would throw the on-screen keyboard over
// the list before the user has even asked to type.
export function focusNetworkSearch() {
  if (window.matchMedia && window.matchMedia('(pointer: coarse)').matches) return;
  document.getElementById('networkSearch').focus();
}
