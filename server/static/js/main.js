// Entry point (the only <script> in index.html). Every other module
// only declares things - importing one has no side effects - and this
// one runs them.

import { loadAuthentication, onceDataVisible, setupAdminActions, setupAuthControls } from './auth.js';
import {
  setupAmountInputForDevice,
  setupCraftDialogActions,
  setupCraftRequestActions,
} from './craft-actions.js';
import { setupCraftOptions } from './craft-options.js';
import { setupCraftHistory } from './craft-history.js';
import { setupAgentsActions } from './agents.js';
import { setupCraftStats } from './craft-stats.js';
import { setupDialogs } from './dialogs.js';
import { setupCraftPlanActions } from './craft-plan.js';
import {
  lastData, pollCrafts, refresh, render, setupCraftsActions, setupNotifications, tickSourceLine,
} from './crafts.js';
import { setupGameDataActions } from './gamedata.js';
import { setupIngredientsActions } from './ingredients.js';
import { setupKitActions, showKitButton } from './multiblock.js';
import { setupBatchActions } from './batch.js';
import { readJobLinkFromUrl, setupJobLink } from './job-link.js';
import {
  parseItemUrlPath,
  setPendingItemFromUrl,
  setupCraftHistoryLinks,
  setupHistoryActions,
} from './history.js';
import {
  setupNetworkActions,
  setupNetworkTooltipEvents,
  updateNetworkSearchHighlight,
} from './network.js';
import { setupMeteorActions } from './meteor.js';
import { setupProductionActions } from './production.js';
import { setupServerBackup } from './server-backup.js';
import { fetchPowerBadge, powerMachineFromUrl, setupPowerActions } from './power.js';
import { openRecipeViewer, recipeViewerFromUrl, setupRecipeViewer } from './recipe-viewer.js';
import { setupRecipeSearch } from './recipe-search.js';
import { setupItemRecipeShortcuts } from './item-shortcuts.js';
import { setupRecipeCheckActions } from './recipe-check.js';
import { fetchStockRules, setupStockActions } from './stock.js';
import { applyHistoryState, focusNetworkSearch, pathToTab, refreshActiveTab, setupTabActions, switchTab } from './tabs.js';
import { setupTheme } from './theme.js';
import { pollEvery, removeLegacyStorageKeys, setupImageErrorRemoval } from './util.js';
import { setupWebhooksActions } from './webhooks.js';
import { setupAssistantActions } from './assistant.js';

// Tells static/boot.js the modules loaded and linked.
window.gcmStarted = true;

// Before anything renders: every event handler on the page. index.html
// and the render functions only carry data-action attributes.
removeLegacyStorageKeys();
setupImageErrorRemoval();
setupDialogs();
setupAuthControls();
setupTheme();
setupAdminActions();
setupGameDataActions();
setupRecipeCheckActions();
setupRecipeViewer();
setupRecipeSearch();
setupCraftsActions();
setupJobLink(() => { if (lastData) render(lastData); });
setupCraftHistory();
setupCraftStats();
setupAgentsActions();
setupWebhooksActions();
setupAssistantActions();
setupIngredientsActions();
setupKitActions();
setupBatchActions();
setupTabActions();
setupPowerActions();
setupMeteorActions();
setupProductionActions();
setupServerBackup();
setupNetworkActions();
setupStockActions();
setupHistoryActions();
setupCraftDialogActions();
setupCraftOptions();
setupCraftPlanActions();
setupCraftRequestActions();

// Reflect whatever URL the page actually loaded on (/, /crafts,
// /power, /network, or /network?item=...) rather than always
// starting on the Crafts tab regardless of how it was linked to.
function initFromUrl() {
  if (location.pathname === '/recipes' && history.state?.view === 'recipes' && history.state.recipe?.stack?.length) {
    applyHistoryState(history.state);
    return;
  }
  const initialTab = pathToTab(location.pathname);
  if (initialTab === 'power') powerMachineFromUrl();
  if (initialTab === 'network') {
    const parsed = parseItemUrlPath(location.pathname);
    if (parsed) setPendingItemFromUrl(parsed);
  }
  switchTab(initialTab, false);  // false: don't push a new history entry
                                  // over the URL we just loaded
  if (location.pathname === '/network') focusNetworkSearch();  // not under an item's popup
  readJobLinkFromUrl();
  recipeViewerFromUrl();
}

setupNotifications();
setupNetworkTooltipEvents();
setupCraftHistoryLinks();
setupItemRecipeShortcuts(openRecipeViewer);
setupAmountInputForDevice();
// scrollLeft can change from cursor movement alone (arrow keys past
// the visible edge), with no 'input' event firing - the overlay's
// scroll position needs its own listener to stay in sync, not just
// piggyback on oninput.
document.getElementById('networkSearch').addEventListener('scroll', updateNetworkSearchHighlight);
updateNetworkSearchHighlight();
// Signed out of a private server there's nothing to fetch until
// signing in (auth.js), not even the tab the page opened on.
function start() {
  initFromUrl();
  refresh();
  // One request at a time each: a stalled server isn't sent a new
  // round every tick (util.js).
  pollEvery(refresh, 3000);
  pollEvery(pollCrafts, 1000);
  setInterval(tickSourceLine, 1000);
  // For the tab badges (tab-badges.js), whichever tab is open. The
  // Network tab also fetches stock rules as it opens.
  fetchStockRules();
  fetchPowerBadge();
  showKitButton();
  pollEvery(() => Promise.all([fetchStockRules(), fetchPowerBadge()]), 60000);
  // Hidden tabs keep polling (slowly, as the browser allows): the
  // completions poll is what shows a notification without Web Push.
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) return;
    refresh();
    refreshActiveTab();
    fetchStockRules();
    fetchPowerBadge();
  });
}
loadAuthentication().catch(() => {}).finally(() => onceDataVisible(start));
