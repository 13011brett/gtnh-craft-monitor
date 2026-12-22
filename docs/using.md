# Using the web page

- [Crafts tab](#crafts-tab)
- [Pins and notifications](#pins-and-notifications)
- [Webhooks](#webhooks)
- [Server status](#server-status)
- [Pattern check](#pattern-check)
- [Power tab](#power-tab)
- [Network tab](#network-tab)
- [Recipes and Uses](#recipes-and-uses)
- [Requesting and cancelling crafts](#requesting-and-cancelling-crafts)
- [Multiblock kits](#multiblock-kits)
- [Batches](#batches)
- [Stock rules](#stock-rules)
- [Limitations](#limitations)

The tab content is in a main landmark for screen-reader navigation.
On a public base, browsing while signed out only fetches shared data;
personal pins and craft requests load when you sign in. If your session
expires, personal updates stop until you sign in again.

## Crafts tab

One card per crafting CPU, updated within a second of each report from the
game. A CPU's card is titled with its name. One that nobody has named in AE2
is shown by its storage, such as `68k #1`, and CPUs that share a name get
their size added, such as `Main 64k #1`, each with a **?** that says so (see
[CPU names](in-game.md#cpu-names)). A busy card shows:

- **Output item** — needs an AE2 **Crafting Monitor** block in that CPU's
  multiblock. Without one, the card shows "Unknown output" and a link to
  [Crafting Monitor](in-game.md#crafting-monitor), which lists what else a CPU
  without one loses. For a job's first few seconds the card can say
  "Starting job…" until the CPU reports what it's making.
- **Progress** — each item or fluid type the job still has to make counts
  as one step, and the bar is the average of how far along each step is.
  It never moves backwards. It counts steps done, not time left.
- **Run time** — how long the job has been running ("≥" for one that was
  already running when the server started), and roughly how long it has
  left. For an item the base has crafted before, in about the same
  amount, the time left comes from how long those crafts took from the
  same progress on, and shows from the start. Otherwise it follows after
  two minutes and 10% of progress, from the pace of the last 10 minutes.
  When both are there, the longer one shows. Hover over it to see which
  it is. Either way it's a guess: machines busy with other jobs make
  a craft slower than last time.
- **Ingredients (N)** — opens a grid of everything the job holds, is crafting
  and is waiting on, laid out like AE2's crafting status screen. It stays
  live while open. Click an item to open its stock history over the grid;
  the browser's Back button closes the top dialog. With an
  [ME Interface Terminal](in-game.md#me-interface-terminal) connected,
  switch it to **Tree** to see the job step by step:
  each step shows how much of it is made, steps being crafted are green
  as in the grid, and finished branches fold away. A step held up at its
  machine turns amber as stuck, and says why and where the machine is:
  - **can't be sent to its machine**: the CPU has the step's inputs, but
    nothing has gone out for `CRAFT_BLOCK_GRACE_SECONDS` (1 minute by
    default). The machine won't take it: its inventory is full, the
    interface is in blocking mode, or a pattern hatch is full. A step
    whose inputs include a sub-component this job hasn't made yet waits
    for it instead.
  - **machine busy with ...**: what was sent there hasn't come back for
    that long, while the same machine finished another step in that time,
    of this job or another CPU's. Two interfaces with the same name that
    touch one block count as one machine.
  - **nothing back from its machine**: what was sent hasn't come back for
    `CRAFT_STALL_SECONDS` (10 minutes by default), and nothing else there
    is moving. The machine may be stopped (power, maintenance, its output
    full, the output not reaching the network), or the recipe is just
    long: the game doesn't say which.

  A folded branch says what's under it ("1 stuck · 2 active"). Stuck steps
  are also listed above the tree; click one to jump to it.

  The tree needs the network's patterns (see
  [The craft tree](how-it-works.md#the-craft-tree) for how it's rebuilt).

Below the cards, **Recent crafts** lists every job that ended on any CPU,
newest first and grouped by day. Each row shows the CPU, how long the job ran,
and an Incomplete badge if it stopped early. Click an item's name to open its
stock history without leaving the Crafts tab. Jobs that were already running when the server started show no
duration, since their start wasn't seen. The list is kept permanently in
`data/app.db`. The filter box above it takes the same syntax as the
[Network tab's search](#search), and **Incomplete** and **Auto** show only
those jobs; both look through the whole list, not just the rows loaded so
far.

**Statistics**, below it, adds up the jobs that ended in the last day, week,
month or ever: how many, how many stopped early or were auto-crafts, the most
crafted items with how long one usually takes, and how much of the range each
CPU spent busy. A job counts once it ends, and its time only from when the
server saw it start, so jobs already running at a restart add no busy time.
**Held up at** lists the machines running jobs' steps were held up at, as
in the live tree, with their coordinates. They're ranked by how long whole
jobs waited on them, with nothing else in the job moving, and then by how
long steps were held up there, split by why. A step that could have come from
several interfaces gives each of them a share. Unlike the rest, this counts
jobs still running.

Pasted into Discord, a link to the Crafts tab previews the busy CPUs, each
with what it's crafting and that item's icon, and an **Open** button.

### Linking one craft

A craft's details (its **Ingredients** dialog) have their own link,
`/crafts?cpu=…&job=…`: it's in the address bar while they're open, and the
link button beside the close button copies it. On phones, this button is
shown in the installed app, which has no address bar; in a browser tab,
share the address from the browser instead. Desktop windows keep the
button too. If the CPU moves on to another craft while they're
open, the link follows. Opened while the craft runs, the link opens its
details over its card, which is outlined. The link keeps working after the
craft ends: the
page then says how it went (finished, or stopped at what progress), when,
and how long it took, with the item's name opening its stock history, over
the CPUs as they are now. In Discord, it previews the same, with the item's
icon; a running craft's preview counts down to when it's due, once the
server has an estimate. Discord keeps a link's preview for a while, so an
old preview can still say the craft is running; the times in it stay
current, and **Open** shows how it is now.

A link only says "how it went wasn't recorded" when the server was down
as the craft ended. A craft that was already running when the server
restarted is still the link's, though the page can't say how long it ran.

## Theme

The page follows your system's light or dark setting. To pick one for
this browser instead, use **Theme** in the settings (⚙) menu: sun for
light, moon for dark, the half circle to follow the system again. It's
there signed out too.

The Power tab's small energy value keeps readable contrast in both themes.

## Pins and notifications

Click the pin icon on a card to pin its job to the top of the page. When a
pinned job finishes, it shows as a completion to acknowledge and, if you've
turned notifications on, triggers a notification. Pins and
completions are saved per user on the server, so they follow you across
devices.

The browser tab shows the same things in the background. Its title counts
what wants a look: finished crafts not yet acknowledged, items under their
stock rules, and a power alert (crafts still running don't count). For
example, **(2) Crafts · GTNH Monitor**. The rest of the title names the open
tab, or the item or craft whose dialog is open. A craft's details also show
its progress there (**45% Iron Ingot**), then **Finished** once it ends, so
a tab left on one craft says how it's going. The tab's icon gets a dot:
red for low stock or power, green for finished crafts. iOS and Safari don't
show the dot, but the title count works there too.

Turn notifications on with the **Notifications** switch in the settings
(⚙) menu. Each browser you turn it on in gets them, delivered through
the browser's push service (Web Push), so they arrive even with the page
closed. Signing out stops them for that browser.

Browsers allow notifications only on a secure origin: `https://` or
`http://localhost`. Opened over plain HTTP from another device, the switch is
disabled with a "Needs HTTPS" note. Use a TLS reverse proxy (see
[Exposing it beyond your LAN](server.md#exposing-it-beyond-your-lan)) or
open the page on the server machine itself.

On phones: Android Chrome works as-is. On iPhone and iPad (iOS 16.4+),
notifications only work after **Share → Add to Home Screen**, opening the page
from that icon, and turning the switch on there.

For push, the server needs outbound HTTPS to the push services
(`fcm.googleapis.com` for Chrome and Android, `*.push.services.mozilla.com`
for Firefox, `*.push.apple.com` for Safari and iOS, `*.notify.windows.com` for
Edge on Windows). Without it, notifications still show while the page is open.
The server signs pushes with a key it generates on first start,
`data/vapid_private.pem`. Keep it with your [backups](server.md#backups):
if it's lost, every browser has to turn the switch off and on again.

## Webhooks

To also post notifications to a Discord channel (or Slack, or anything that
takes a JSON POST), an admin adds one or more webhook URLs under
**Settings (⚙) → Webhooks**, one per line, and picks the events. A Discord
webhook (**Channel settings → Integrations → Webhooks**) gets an embed with
the item's icon; any other URL gets a JSON body with `event`, `title`,
`body`, `icon` and `url`, plus a `text` line that Slack-style incoming webhooks
show as is.

Unlike push notifications, webhook posts are for the whole base, so the
dialog picks what's sent:

| Event | Sent when |
|---|---|
| `crafts` | a pinned job finishes or stops (anyone's pin; one post per job) |
| `autocraft` | a keep-in-stock target's auto-craft fails |
| `stock` | a low-stock alert fires. Off by default, since alerts are each user's own; on, it posts once per item, without saying whose alert it was. |

A post about a craft links to [that craft](#linking-one-craft), and the
others to the item's page. Icons and links need `PUBLIC_URL`, the address the
page is reached at from outside; without it, posts are text only. **Send test** in
the dialog saves it and posts a test message to every URL.

On the server, `WEBHOOK_URLS` (and `WEBHOOK_EVENTS`, with the event names
above) set them in the environment instead: the dialog then only shows how
many there are and can't change them. `WEBHOOK_HOSTS` limits the URLs set on
the page to a list of hostnames; see [Configuration](server.md#configuration).

## Server status

Admins get a **Status** dialog (**Settings (⚙) → Status**). The
in-game computers are listed under it (see
[From the web page](in-game.md#from-the-web-page)), and above them a
**Server** section shows:

- each feed from the game (crafting CPUs, the ME network scan, patterns,
  each power machine), with how long ago it last reported. A green dot
  means it's current; amber means it's late (crafts after
  `STALE_AFTER_SECONDS`, power after 5 minutes, the network after an hour
  or a scan running over 30 minutes, or after three of the script's own
  intervals if it's set to report less often), crashed, or had its last
  scan turned away as incomplete. A turned-away scan says how many of its
  chunks arrived, how many errors the scanner hit, and the last of those
  errors (older scripts don't send it), so a scan that keeps being turned
  away can usually be explained from here, without the in-game debug log.
  A grey dot on Patterns means there's no ME Interface Terminal, which is
  optional.
- the size of each database and the free space where they're kept.
- when stock history was last thinned, and how many rows that removed.
- how many browsers get push notifications, and how the last webhook post
  went.
- how long the server has been up, its release, and the game data version.
  When a newer release is out, it says so, with a link to what's new; a
  dot on **Settings (⚙)** and a line under **Status** in its menu point
  here. Updating the server is done where it runs (see the
  [README](../README.md#updating)). Anyone signed in sees the release in
  the settings menu.

Until a tab's script first reports, the Crafts, Power and Network tabs
say which script they're waiting for. Admins get a **Connect a computer**
button there that opens this dialog at
[Connect a computer](in-game.md#from-the-web-page).

## Pattern check

GTNH doesn't publish its recipe changes, so after an update a processing
pattern made for the old recipe can quietly stall a machine. The pattern
check compares two GTNH versions' GregTech recipes and lists the patterns
a change affects. It needs your patterns, so an
[ME Interface Terminal](in-game.md#me-interface-terminal).

- **Before updating** (admins): **Settings (⚙) → Game data**, pick the
  new version in the list, then **Check patterns** under *Pattern check*.
  Only that version's recipes are downloaded (about 2 MB); the icons in
  use don't change.
- **After updating:** if you forget to switch the game data, admins get a
  notice once your patterns or crafting jobs use items only a newer
  version has (see
  [When the game updates](server.md#when-the-game-updates)). Once an
  admin switches the game data to the new version, operators and admins
  get a notice at the top of the page if the update affects any pattern.
  **Show patterns** opens the list, and **Settings (⚙) → Pattern check**
  shows it again later. The notice's &times; hides it for that update,
  for every operator and admin.

Operators see only the last update's check (the game data in use against
the version before it): checking another version downloads its recipes,
which is an admin's call. Viewers don't see the check.

Each pattern lands in one of these:

- **Broken:** nothing makes the pattern's output from its inputs any more,
  or not in those amounts. The check shows the old recipe and what makes the
  output now. When no GregTech recipe makes it at all, it says so: an item
  nothing makes or uses any more was removed (GTNH often leaves an
  Unpackager recipe to take your stock of it apart); one that's still used
  may be made outside GregTech now, at a crafting table or in another
  mod's machine.
- **Moved to another machine:** the same recipe, now in another machine
  (its pattern needs to move).
- **Changed outside the pattern:** the pattern still matches, but
  something it leaves out changed: a gas or fluid supplied separately, the
  programmed circuit, a catalyst, the voltage tier, the coil heat, or a
  new byproduct that will fill the machine's output.
- **Not checked:** it matched no GregTech recipe in the older version
  either: another mod's machine (Thaumcraft, Botania and the like), or a
  setup the check can't follow.

Patterns don't have to list everything. An EBF pattern without its gas or
circuit matches, and so does one scaled up (16 dust to 16 ingots). An EBF
pattern can also output the cooled ingot and leave the hot one to a
vacuum freezer. The pattern's machine comes from the name the ME Interface
Terminal shows for its interface or hatch, when that's a GregTech
machine's name (or starts with one), or else from the other patterns on the
same interface. When neither tells, the check takes any machine that made
the recipe before, and says so. Crafting-table patterns aren't checked:
AE2 already marks those invalid itself.

## Power tab

Stored EU over time. The Hour, Day, Week, Month, and Lifetime
ranges are downsampled on the server to at most 800 points, so long ranges
stay fast. Readings are kept in `data/power.db`.

Above the chart, an arrow shows the machine's net EU/s over the last 5
seconds, from the LSC's own averages (hover it for input and output separately), and a line gives the
rate over the past hour with the time until the machine is full or empty
at that rate. The estimate needs at least 10 minutes of readings. The
arrow and the hour's rate are green while the machine fills and red while
it drains.

When the tab's red dot is on, the button of the machine it's about is red
too.

With several machines (`MACHINES` in
[power_monitor.lua's settings](in-game.md#power_monitorlua)), buttons above
the readout switch between them, and the page's URL
(`/power?machine=Batteries`) keeps the choice for links and link previews.
In Discord, a link to the tab previews the latest reading and the day's
chart.
The unnamed machine shows as **Main**, and the tab badge follows it
(the wireless network instead, while it reports). The buttons put the
wireless network first, then the machines by size, largest first (an LSC
in wireless mode by its threshold).

Unnamed machines on different computers each get a chart of their own.
When a second one reports, **Main** becomes **LSC 1** (keeping its
history) and the new one **LSC 2**; a storage machine that isn't an LSC is
numbered **Storage 1**, **Storage 2**. A machine keeps its number for good:
a bigger one later only changes the order of the buttons.

Admins can rename the machine shown with **Rename…** beside the buttons.
Its history keeps the new name, and so do its script's readings from then
on; nothing needs changing in the game. A link to its old name opens the
default machine instead. While there's an unnamed machine, no other can be
named **Main**, which it goes by (its link is `/power?machine=Main`).

With an LSC reporting and EU in your wireless network, there's also a
**Wireless** entry, first among the buttons. The network has no capacity, so
it shows only stored EU and its rate, with no fill; its button shows its EU
(`64.9P`) where the others show how full they are.

While the wireless network reports, it's what the tab opens on, and what
link previews show. The tab button then shows the network's EU (`64.9P`)
instead of a fill, and its red dot means the past hour's rate would empty
the network within a day.

An LSC in wireless mode keeps only its wireless threshold (60T EU per UHV
capacitor, ×100 a tier above) and trades the rest with the network every
5 minutes: it uploads what's above the threshold and downloads up to it.
So the Power tab measures it against its threshold, not its capacity: its
button and readout say how full that 5-minute buffer is, past 100% while
it holds a surplus waiting for the next upload, and its chart draws the
threshold where the capacity line would be. Instead of an "Empty in" line
it says what it sent to or drew from the network over the past hour, from
how far above or below its threshold it climbs between rebalances (it
needs about 10 minutes of readings first; server lag makes it read a little
high). When it's drawing, the line also gives the most it can
refill: one threshold every 5 minutes (20T EU/s for one UEV capacitor). A
draw near that needs more capacitors. If it drops under 10% of its threshold,
the tab's red dot comes on: it's draining faster than the network can
refill it, and it needs more or higher-tier capacitors. An LSC that's not
in wireless mode still turns the dot on when it's under 10% full, even
with the wireless network as the tab's default.

## Network tab

Every item and fluid in the ME network, with icon, name, and amount (fluids in
mB), and its essentia with Thaumic Energistics installed. It refreshes every
minute, but its data changes only when a scan finishes.

Kit-slot outputs are hidden from this list: both the initial Command
Block and the tagged "… kit" (or "… kit #2") outputs generated as those
slots are reused.
The scan data is still available to the planner and item history.

- Click an item to open its stock history chart. The full item name wraps
  onto additional lines when needed, including on phones; pin, copy-link
  and close stay at the top right. The copy-link button is hidden in phone
  browser tabs, where the browser can share the address; it stays visible
  in the installed app and on desktop. Each item has its own URL
  (`/network/item/<mod:internal:damage>`, `/network/item/@<aspect>` for
  essentia) that can be shared, and the link button in its dialog copies
  it; link previews
  include the item's icon, the current amount and a chart. Discord reuses
  its preview of a link for about half an hour; to get a current one, post
  the link with a query string added (`?v=2`). Discord's
  [Embed Debugger](https://discord.com/developers/embeds) shows how it
  reads a link. Under the amount, the popup shows
  how fast it changed over the chosen range and, if it's falling, when it
  runs out at that rate.
- Pin items to keep them at the top of the list.
- Sort by **Change** to see what's being used up: items are ordered by how
  much of their stock went over the last **Day** or **Week**, emptied ones
  first and the ones that grew last, each labelled with the change
  ("−80%"). Comparing shares rather than amounts lets items and fluids
  sit side by side. The tooltip gives the amount at the start, the rate,
  and when it runs out at that rate. An item whose history starts inside
  the range is measured from its first recorded amount.
- The last scan is saved to `data/item_history.db` and restored when
  the server restarts. Until the next scan completes, the page marks the data
  as restored rather than live.
- Stock history keeps every change for 30 days. Older history keeps the last
  value of each hour, and after a year of each day, so charts over long
  ranges look the same while the file stops growing quickly (a base with
  ~8,000 items records about 20,000 changes a day). A background job does
  this daily; `HISTORY_HOURLY_AFTER_DAYS` and `HISTORY_DAILY_AFTER_DAYS` set
  the ages, and `0` keeps everything.

Hovering an item shows its description, with the name in its rarity's
colour and its mod's name below; hold **Shift** to see what the game shows
with Shift held, such as a multiblock's structure. A craft's ingredients
and a crafting plan's items show the same tooltip, with their counts in it.
So do the icons of the steps in their Tree views and of the blocks in a
multiblock kit, without counts, which their rows already show.
The item's dialog shows
the same, with a **Shift** button, and its ore-dictionary names: click one
to search for it. Descriptions are the items' in-game tooltips below their
name (a GregTech machine's type and info lines, a material's formula, a
fluid's temperature), from the game data, starting with the item's or
fluid's GregTech formula where the tooltip doesn't have it.

### Search

The search box takes NEI's syntax, matched against item names and ignoring
case. Press `/` on any tab to jump to it.

| Query | Matches |
|---|---|
| `molten neutronium` | items with both words, in any order, each in the name, description or an ore-dictionary name |
| `copper\|tin` | items with either |
| `"air shard"` | items with that exact phrase |
| `@gregtech` | items from mods whose id or name contains `gregtech` (`@industrialcraft` and `@ic2` both work) |
| `#dtpf` | only the description, not the name, as NEI's `#` does |
| `$ingotiron` | only the ore-dictionary names |
| `=sio2` | items whose chemical formula contains `sio2`, sub- and superscripts read as digits (GregTech's `=`) |
| `-dust` | items without `dust`; `-` also works before `@mod`, `#`, `$`, `=`, `a\|b` and `"phrase"` |

Plain words match descriptions and ore-dictionary names as well as names, as
NEI's default search modes and AE2's terminal do: `boundaries` finds the
Dimensionally Transcendent Plasma Forge by its tooltip. `#`, `$` and `=` take
`a|b` and `"a phrase"` too. Game data built before descriptions existed has
none of them, so `#`, `$` and `=` match nothing, and `@` matches mod ids
only.

### Keyboard

The grid works from the keyboard too: **↓** from the search box (or **Tab**)
goes into it, the arrow keys, **Home**/**End** and **Page Up**/**Page Down**
move, and the focused item shows its tooltip. **Enter** opens the item, **C**
opens the craft dialog (as middle-click does), **P** pins it, and **Escape**
(or **↑** from the top row) goes back to the search box. Closing a dialog
with Escape returns to the item it was opened from.

Elsewhere, item names on the Crafts tab and the cells in a CPU's ingredients
are reached with **Tab** and open with **Enter**. **Tab** stays inside an open
dialog, and closing one puts focus back where it was.

**R** opens Recipes and **U** opens Uses for the item under the pointer, or the
focused item when none is hovered. This works in Network, on craft item names,
in CPU ingredient grids and in crafting-plan list cells, as well as inside the
recipe browser. Closing the recipe book returns to the underlying view. Typing
in a search/amount field keeps normal text entry. Shortcuts use the item/fluid
identity, so old name-only craft reports and essentia do not open a recipe book.

## Recipes and Uses

Choose **Recipes** in the main toolbar, or the book icon beside the settings
cog on mobile, to search items and fluids, including those absent from your
ME network. This search is separate from the
Network inventory filter. Match words in a name or registry ID; `@mod` narrows
item results by mod ID (for example, `@gregtech circuit`). Use **All**, **Items**
or **Fluids** and the page arrows to browse more results. Some named items have
no supported recipe; selecting one says so.

Results come in NEI's order: Minecraft's own items first, then by mod, as
in game, with fluids after the items. A search puts exact name matches
first, then names that start with it. Items NEI groups together (every
1x wire, every fine wire, a mod's colours of one block...) collapse into
one result, shown as two stacked icons on a tinted background, as NEI's
item list does. A search that only matches one group opens it. Alt-click
a group, or Alt+Enter on it, to open or collapse it, and **Expand
groups** / **Collapse groups** above the results to do it to all of them;
the book remembers which you opened. On touch screens a group's row has a
**+N** button instead. Game data exported before the recipe book knew NEI's
order and groups is sorted by name, without groups.

On a wide window the recipe book stays in a right-hand drawer alongside the
recipe; on a narrower one it opens over the page and closes when you choose a
result. With a mouse, results use a dense icon grid at any width: hover or
focus an icon for its name, details and amount in the system. Each page fills
the available rows and columns, adapting when you resize the window. Scroll the
wheel over the results to turn pages; scrolling past either end wraps around.
On touch screens, named rows have **← Recipes** and **Uses →** buttons instead.
Tapping the icon or name also opens recipes. Counts stay in tooltips. On a
phone you can also swipe left on the small handle at the right edge of the
Network page to open the book, or swipe right across its heading to close it.
**Find** inside a recipe opens the same search without losing your current
recipe.

Click a result for recipes, right-click or choose **Uses** for its uses, or
Shift-left-click for its stock page. On desktop the book stays open beside the
recipe or stock page. **R/U** work on hovered or focused results;
typing in the search field keeps those letters as text. Enter selects the first
result, and Down moves focus from the search field into the results. Escape
closes search first, leaving an open recipe underneath. Recent lookups stay in
view while you search: two rows under the items on desktop, as in the game, and
a row you can scroll sideways above the results on mobile. Up to 24 are remembered in this
browser for the selected GTNH version and can be cleared.

Pages turn without waiting where they can: the pages either side of the one
shown are loaded ahead, icons included, and pages already seen are kept while
the book is open. A page that still has to load keeps the old one on screen
until it arrives.

If installed game data lacks recipes or searchable item names, the book shows
an update message pointing administrators to **Settings → Game data**, rather
than reporting no matches. Older data that supports search continues to work;
its recipe coverage may be smaller than a newer export's.

Open an item's stock page and choose the book icon beside its pin and link
buttons to open its recipes; **Uses** is one switch away inside the book. The
footer keeps the crafting and multiblock-kit actions.
The separate recipe dialog works for items and fluids, including ingredients that are not
in the ME network. It reads the GTNH version selected in
[Game data](server.md#game-data).

**Recipes** shows ways to make the item; **Uses** shows recipes that take it.
The recipe book uses the game's grey window: category tabs protrude from the
top and machine icons from the left. The toolbar at the bottom shows the item
the page is for, in a slot with its name beside it (on a phone, just the slot),
and a **Recipes | Uses** switch for it. The switch works like **R**/**U**: the
browser's Back returns to the other side. A side with nothing on it, such as
Uses for an item no recipe takes, is greyed out. It opens the first available category, or the category
in a shared link. Hover or focus a tab for its category name, recipe count and
mod where known. The selected tab joins the frame, with its name in the first
navigation row. That row's arrows select the previous or next category.
A tab shows the icon NEI gives the category, or else its first machine's; categories with neither use initials. Swipe/scroll the tabs or use
their side arrows when there are more tabs than fit. With a tab focused,
**Left/Right** and **Home/End** move between tabs; **Enter** or **Space** selects
one. The second navigation row shows **Page X/Y**; its arrows move between
recipes in the selected category, one recipe per page.
On phones and touch devices, the book fills the screen. Machine icons sit in a
horizontal strip below the swipeable category tabs, leaving the full width for
the recipe. Page and category arrows have larger touch targets, and you can
also swipe across the category or page bar: left for the next one, right for
the previous one. Pages wrap around at either end.

Touch interaction follows the device’s primary pointer, not the window width.
A narrow desktop window keeps hover tooltips and direct click navigation.

On touch devices, tap an ingredient, output, machine or essentia icon to inspect it in a fixed
bottom sheet. It uses the same tooltip content as desktop, including **Amount
in system**, plus the recipe quantity. Choose **Recipes**, **Uses**, or **Stock**
when available; tapping an icon itself stays on the current recipe. Essentia
has details and Stock, while vis costs have details only. **More details**, under
the text, shows information that normally requires Shift. A long tooltip fades
out at the bottom while there's more to scroll; drag the sheet's handle up to
make it taller. Tap another icon to update the sheet, close it with **×**, tap
outside it, or drag its handle down.

Pinch the recipe to zoom, then drag to see the enlarged card; double-tap to fit
it to the window again. Changing the recipe page or category resets zoom and
closes item details.

Loaded recipe batches are reused when you revisit an item or category. After
the selected recipe appears, the book loads neighboring categories and the
next batch in the background. Items with many recipes still load in batches;
opening one does not download every recipe. Fast wheel bursts skip loading
categories passed on the way to your destination.
The selected tab and category heading change immediately. If its recipe is
still loading, a loading indicator appears in the recipe area while the page
count and machine navigation remain available.
The mouse wheel over the window also changes recipe pages: down for next, up
for previous. Over the top tabs, their empty reserved space or the category
title, it changes machine categories instead. The machine sidebar and open
help keep their normal scrolling. Horizontal gestures and
modified wheel gestures keep the browser's usual behavior.
Rapid wheel turns advance through multiple pages or categories; they are not
limited to one step per turn. Wheel paging wraps from the last page to the first, and from the first to the last.
When another recipe page needs a new batch, its current card stays visible
until the destination arrives. Recently visited categories return immediately
to their previous page while the viewer checks that the game data still matches.
Crafting comes first, then furnace recipes, then GregTech and Assembly Line recipes by absolute
EU/t and duration, with approximate NEI displays last. Machine recipes show voltage, time, heat and output chances
where available. Crafting recipes use recessed game-style slots and a large crafting arrow. The
heading reads **Shaped Crafting** or **Shapeless Crafting**, depending on the
recipe shown; shaped recipes keep empty positions in their grid. A zero-size input is labelled **not used up**, or **NC** in a
positioned preview, where **NC** appears in yellow at the top-left of the icon.
Fluid previews fill their slots, with compact litre quantities such as **3kL**
and **2.5ML** in larger lettering. Fluid stock amounts in tooltips use mB.

Infusion essentia and arcane vis icons support the same hover and keyboard-focus tooltips as recipe items. Infusion essentia tooltips show the amount in your system when network stock is available.

On desktop, the machine sidebar attached to the left of the window shows the exported variants
and tiers as icons. Hover or focus one for its standard item tooltip, including
its current amount in the ME network; hold **Shift** for extended details.
Left-click or **R** opens that machine's recipes; right-click or **U** opens its
uses. Machines without an exported item identity show initials and a name.
On touch screens the machines occupy a horizontal strip above the recipe. Long
machine lists scroll independently from the recipe.

Newer bundles show positioned previews for Assembly Line, standard GregTech
layouts and captured NEI displays. Infusion previews show the central item,
surrounding ingredients, instability, essentia amounts and research name. The
research label does not indicate whether your player has completed it. Exact
NBT display variants can change an icon or its label while keeping the recipe's
item identity for navigation. The rendered recipe card includes total EU before
overclocking, usage and time on the same grey canvas as the diagram, with pixel
lettering. The canvas keeps its grey background and black text in either theme,
including when the browser automatically darkens pages. Production usage includes
the voltage tier in GregTech's colours. Item quantities use larger
white pixel digits with a dark shadow, without a solid box over the icon.
Large totals use scientific notation from one trillion EU; hovering the total
shows the exact value. Large item counts use compact quantities to stay legible.
Updated bundles use NEI's category titles and display-stack getters, including
Condensate Assembling's metadata-backed fluids, assembly-line pipes and maximum
nanite tier. Display substitutions do not change the underlying production recipe.
Captured conditions appear directly below the costs in the same pixel lettering,
for example **Needs Cleanroom**. False or empty requirements are omitted; there
is no separate requirements expander. Long conditions wrap to fit the card.
Custom NEI graphics and dynamic costs can still require checking in game.
Arcane crafting previews show vis costs as named aspect glyphs with counts,
alongside the ingredients and output. Research is a short label; exported
player-state and internal NEI stack fields are omitted.

Assembly Line targets have their own **Scanner** or **Research Station** category
tab at the top. It shows the research item, the target it unlocks and the Data
Stick, with research costs printed inside its recipe card. Scanner research shows
time and total EU; Research Station research shows total computation, minimum
computation per second and NEI's **Max EU** estimate. When multiple amps are
required, voltage and amperage appear separately from total usage. These tabs
also appear in **Uses** for the research item. Scanning unlocks the pictured target's
Assembly Line recipe; it does not manufacture the target.

Ores have a **GregTech Ore Processing** tab, as NEI Custom Diagram adds in
game. It draws the whole processing tree on one page: the ore (every stone
type, cycling) and its raw ore, through the macerator, ore washer, chemical
baths, thermal centrifuge, sifter, centrifuge and electromagnetic separator to
dust, with each step's machine and byproducts and their chances. The tab is in
**Uses** for the ore and every stage it passes through, and in **Recipes** for
everything it makes. Steps the game has no recipe for are left out. The
server draws the tree from the GregTech recipes it already has, so it works with
game data exported before it was added. **Space Mining** recipes print the
module tier, distance, asteroid size, minimum computation and weight under
the costs, as NEI does.

**Vein Stats** and **Small Ore Stats** say where an ore generates, as
gtneioreplugin's pages do in game. A vein shows its primary, secondary, between
and sporadic ores, its height and weight, and the dimensions it generates in;
hover a dimension for the vein's chance per ore chunk there, its share of the
weight of every vein in that dimension. A small ore shows its height, amount per chunk, drops and dimensions. As in
NEI, they are found by material: they're in **Recipes** for the ore in any stone
type, its raw, crushed, purified and centrifuged ore, its dusts and its gems,
even for a stone the vein doesn't generate in. As GregTech's own NEI pages do,
an ore's **Recipes** also show GregTech recipes making the same ore in another
stone type of its block: Space Mining's End Bauxite Ore shows for Bauxite Ore.
They're also in **Uses** for a
dimension's icon, which lists every vein and small ore found there. They need
game data exported since they were added.

Blood Magic's **Meteor Ritual** shows each focus's meteor: the blocks it brings
with their chances, the LP it costs to summon and its radius. It needs game data
exported since 2026-11-17.

Tabs are in NEI's order: GTNH's NEI config puts some first (GregTech Ore
Processing before all others) and some last; the rest go by name, after
crafting and the furnace. Game data exported before 2026-11-17 only knows
GregTech Ore Processing's place.

Hover an ingredient or output for the same instant item tooltip used in the
Network browser: rarity colour, exported description and mod name. Hold **Shift**
for extended details where available. Item tooltips show **Amount in system**
with a gold quantity from the latest network report, also in ingredient grids
and crafting plans. Recipe tooltips show stock rather than repeating the recipe
quantity, which is already on the icon. Non-consumed slots keep their **NC**
overlay. Before any network report is available, the stock line is omitted.
Recipe identities without a specific NBT variant count all matching variants;
wildcard-damage ingredients count all matching damage values.
The tooltip follows the displayed
alternative and also appears when a stack receives keyboard focus.

**Left-click** any ingredient or output to open its recipes. **Right-click**
opens its uses. **R** opens recipes
and **U** opens uses for the stack under the pointer, or the focused stack
when no stack is hovered. **Shift-left-click** a concrete item or fluid to open
its stock page; Back returns to the recipe. Wildcard ingredients keep normal
recipe navigation because they do not identify a single stock item. Slots with alternative
ingredients cycle through a sample of their icons; holding the pointer or
keyboard focus on a slot pauses it. Reduced-motion settings keep a still
choice. In crafting grids, the tooltip names the ore entry when known and says when the
sample is smaller than the full alternative count. Every exported alternative is
included in Uses searches.

The **Back arrow** at the bottom and browser Back/Forward move through visited
items. The selected category, recipe page and scroll are kept when returning
to a recent selection.
Closing the dialog with **×**, Escape or its backdrop returns to where it was
opened. Hover the item in the toolbar for its game tooltip, with its
description, ore dictionary names and amount in the system; click it for its
stock page, and browser Back returns to the recipes. On touch devices, tapping
it opens the same details sheet as a recipe's icons. The magnifier opens the
item search.
The `/recipes?key=...`
address follows the item, direction, category and page, so it can be copied
or bookmarked to come back to that exact recipe; a fresh link opens over the
Network tab. Turning pages updates the address without adding Back steps.
Pasted into Discord, the link previews that recipe: what goes in and what
comes out in words, with its machine's costs, and a picture of the recipe as
the book draws it. Discord shows only the first frame of an animated image
in a preview, so animated icons appear still. A private server previews no
recipes, as for its other links.

The hint line above the toolbar (**Hover icons for details · Help**, or
**Tap icons for details** on touch devices) opens the shortcut help. When an
item has no recipes, the book says what the installed bundle covers. New bundles include supported GregTech,
crafting-table and furnace recipes; older bundles have GregTech only. Custom
NBT-dependent conversions and handlers that need a live world or player may be
missing. Format-3 bundles add Assembly Line recipes with Scanner or Research Station
requirements. They also include **NEI display recipes**, such as AE2
inscriber, Avaritia, Botania and supported magic recipes. These displays can omit
extra costs, catalysts or dynamic behavior; check NEI in game. Captured costs
and conditions are printed inside the recipe card. Research requirements are
shown separately from production inputs. An approximation note above the
toolbar flags a recipe whose NBT or custom matching rules are not fully
represented. No results means
there is no supported recipe for that selection in this bundle, rather than
proof the item cannot be made. With no recipe data installed, the dialog says
so; an admin can pick game data and then **Retry**.

### Bees

Every species of a Forestry bee has its own entry in the recipe book: search
`Diligent` to get the Diligent Princess, Drone and Queen. The same goes for
saplings, butterflies and pollen, which also store their species in NBT. A
species' **Recipes** show only the ways to breed that species, and its **Uses**
only the breeding it takes part in. The item without a species (**Scanned
Princess**, for example) still lists every species' recipes.

A **Bee Breeding** card shows the princess and drone a mutation needs, the
queen it can make, the mutation's chance (**Chance: 10%**), and any conditions
it has, such as a temperature, a biome, the time of day or a foundation block.

The **Bee Breeding Tree** category shows the species' ancestry the way Bee
Better At Bees draws it in NEI, up to four generations. Red lines join each bee
to its two parents, with the mutation's chance under the bee. Hover a chance to
see the mutation's conditions. Base species, which come from hives, have no
parents. Click any bee in the tree to open that species, including the ones on
the bottom row, to follow its ancestry further.

A queen's **Uses** include **Bee Produce**: every comb and other product the
species makes, each with its chance per work cycle, as NEI Addons lists them.
That includes its specialty products, which a bee only makes while its
conditions for them are met. Game data built before this change lists only the first product.

A bee from your ME network opens its own species' recipes, as long as
OpenComputers sends item NBT (on by default in GTNH; see
[In-game setup](in-game.md)). Its **Amount in system** counts only that
species.

## Requesting and cancelling crafts

Requires an operator or admin account. Craftable items and fluids in the
Network tab have a small Blank Pattern icon in the corner.

- **Left-click** a craftable item that has no stock, or **middle-click** any
  craftable item, to open the request dialog. This matches AE2's terminal.
- Left-clicking an item that is in stock does nothing, since the page can't
  extract items.

The amount can be written as `10k`, `1.5M` or `2G`, or as arithmetic such as
`4*64+10` or `(10k-2k)/2`; the dialog shows the result before you submit,
rounded to a whole number, up to 1,000,000,000,000 (`1T`) in one request. The
stock rule fields below take the same forms.

With an [ME Interface Terminal](in-game.md#me-interface-terminal)
connected, the dialog also shows the **crafting plan** for the amount you've
typed, before you submit, built from your patterns (see
[Reading patterns](how-it-works.md#reading-patterns)). Without one, it says
a terminal is needed and links to how to connect one. Like
AE2's own Request Craft screen, it has two views:

- **List**: every item the plan touches, missing ones first. As in the game,
  an item taken from stock shows how much the plan takes ("Available") and
  what share of the stock that is ("Used", red for all of it, then orange,
  green and blue). An item that's crafted shows how many.
- **Tree**: the recipes step by step, as a collapsible outline. Each step
  says how much it needs, how much comes from stock, how much is crafted and
  on which machine. A closed step with something short under it says how
  many steps are short there. **Hide all available** shows only the way to
  what's missing, already opened. Where several patterns make the same
  item, pick another one to see that plan instead. Endgame plans can run
  past 100,000 steps; they're planned in full, so the list and the missing
  items cover all of it, and the tree loads deeper steps as you open them.

Above both views is everything the plan is short of. Click an item there to
jump to where it's short in the tree; click it again for the next place. If
the plan would take an item from at or above your low-stock alert or a
keep-in-stock target to below it, a **stock rules** button beside the views
lists those items. An item that was already below its rule isn't listed,
since the plan didn't cause it.

Under the amount are the two options from AE2's own request screen:

- **Ignore missing** starts the craft even if ingredients are missing. The
  job makes what it can and waits for the rest to reach the network. It's
  for one request, and off again the next time you open a dialog. While the
  job runs, what it's waiting for is listed with the items being crafted, as
  AE2 reports both the same way.
- **Lite crafting** has AE2 use its much faster, simpler calculation, for
  crafts that take minutes to plan. It uses one pattern per item, without
  ore-dictionary substitutions or pattern priorities, so a craft that needs
  those may be refused. The page remembers the choice in this browser. Off
  means your network's own setting, which a Network Tool can turn on for
  everything.

Multiblock kits and batches have the same two beside their Request button.
They need GTNH 2.9.3 or newer (see
[In-game setup](in-game.md)); with an older one they're greyed out and say
so. The plan shown is the same with either option on.

The plan is the server's estimate from your patterns and the last network
scan, worked out the way GTNH's AE2 plans (see
[The crafting plan](how-it-works.md#the-crafting-plan)). AE2 may still
differ, and the Request button works whatever the plan says.

Items that differ only in NBT (GregTech turbines of each material, seeds,
bees) are separate entries in the grid, and requesting one crafts that
variant. A variant that hasn't been scanned since the server started fails
rather than crafting the wrong item.

After you submit, a pending card appears. Planning a large craft can take from
under a second to several minutes, and the request survives closing the tab.

- **Accepted** — the pending card is replaced by a pin on the CPU that AE2
  assigned, and the job is tracked like any other pinned craft.
- **Failed** — the card turns red with AE2's reason (usually
  `request failed (missing resources?)`) until you dismiss it.

To cancel a running job, click **×** on its card in the Crafts tab. The
dialog names what the job is making and how far along it is. If the CPU has
moved on to another job by the time you confirm, even one making the same
item, nothing is cancelled and the dialog says so.

## Multiblock kits

A kit lists every block a GregTech multiblock is built from: its
controller first, then its casings, coils, glass, pipes and so on, with how
many the network has. Open one with
**Multiblock kit** in a controller's item dialog, or **Multiblocks** in the
Network tab to pick a multiblock by name. When the controller is craftable,
its item dialog shows equally sized **Multiblock kit** and **Request Craft**
buttons: the blue kit button requests the structure's blocks, while the
gray Request Craft button requests the controller itself. The dropdown
lists controllers
stored in the network or available to craft, and refreshes each time you
open the kit dialog from **Multiblocks**. The searchable picker sits
directly above the preview and materials. When opened from an item's
dialog, the kit is fixed to that multiblock and the picker is hidden;
its name and icon appear in the header. The quantity input beside
**Review & request** multiplies the kit: **2 ×** means two multiblocks.
The input stays beside the action on mobile too. It needs game data built
since kits were added; the button isn't there without it.

After a request is accepted, the page remembers your chosen coils, glass,
structural sizes and separate-craft setting **for your account and that
multiblock**, including when you sign in from another browser. The kit
quantity always starts at **1**. Each material's Request amount is
calculated again from the current stock, so a previous shortage isn't
requested twice.

Multiblocks with tiered parts have a picker for each, named after the
hologram projector's channel for it: **Coil** and **Glass** list the blocks
they take directly in the material row, beside its counts. The block icon
is centered in its row, including the amount slider, and stays in the same
column as the other materials, with the channel's name below the selector.
**Length**, **Height** and the like are sliders above the
preview, with the chosen number beside them, as is **Tier**: the
projector's stack size, for multiblocks that read it, such as the Nano
Forge's tier (1–4), the PCB Factory's (1–3), a Cleanroom's width or a
YOTTank's height. It needs game data exported since it was added. The kit
updates when you let go of a slider, or with each arrow key press. A block setting without a corresponding material row appears
there too. The themed menus show each block's icon and mark the current
selection with a check. Type in
the multiblock picker to search; use the arrow keys and Enter to select,
or Escape to close a menu without changing your choice.

- **Need** is the most the multiblock takes. Hatches, buses, mufflers and
  maintenance hatches aren't in the kit, as you pick your own; every spot
  that takes either a hatch or a casing counts as a casing.
- **In network** is from the last scan, orange where it's short.
- **Request** (operators and admins) starts at what's missing of each
  block the network has a pattern for. Type an amount, or drag the slider
  under the block, from none to all the kit needs. Lower it for the hatches
  you'll put in casing spots, and for walls you share with another
  multiblock. A block without a pattern says so and can't be requested.

Choose **Review & request** to move to the crafting plan before starting
the craft. **Back to kit** returns to your parts and quantities without
losing your choices. The review shows the quantity as plain text (for
example, **2 kits**); go back to change it. The final **Request** button
starts crafting.

If no pattern scan is available, the button stays **Request** and sends
the craft directly. A note explains why no preview is available, including
how to connect an ME Interface Terminal when one is missing. The terminal
is needed for the preview, not for submitting a craft request.

**Request** asks for the kit as **one job** where the base has a
[kit interface](in-game.md#kit-interface): AE2 plans every block together,
so what they share (the plates two casings both need) is made once, runs
it on one CPU, and puts the blocks in the network when they're all done.
The job shows on the Crafts tab as making "*multiblock* kit", or
"*multiblock* kit #2" while another kit of that multiblock is running.
AE2 uses
what's in storage first, so the kit asks for what's in stock of each block
plus the Request amount, and crafts the Request amount. That stock goes
through the kit with the crafted blocks and comes back with them.

**Add to batch** puts the blocks Request would ask for into your
[batch](#batches) instead of requesting them, to request them later with
other items (another multiblock's blocks, say), planned together.

Tick **Craft each material separately** to queue each block as its own
craft instead, as if you'd requested them one by one: each lands in the
network as soon as it's done. Without a kit interface, that's how a kit is
always requested, and the box says so. The choice sits to the left of
**Review & request**, with its explanation underneath; on mobile it stacks
above the button. Switching modes keeps the dialog and its buttons in place.
The review shows the chosen mode, and **Back to kit**
lets you change it. The page remembers the choice.

Switching a component to a tier with no crafting pattern keeps its row height
steady; the unavailable quantity slider is hidden and the row says **no pattern**.

If no kit slots are detected, **Set up a kit interface** links directly to
the illustrated [setup guide](in-game.md#kit-interface), including the
placeholder processing pattern and return-network wiring. You can still
request the materials separately while setting it up.

The review (signed in; **Review plan** for viewers) shows the [crafting plan](#requesting-and-cancelling-crafts)
for everything Request would ask for, all together, before you request it:
the same List and Tree views as a single craft, with one root for the kit
and each block under it, and one Missing list for the lot. Going back to
change a Request amount and reviewing again updates the plan. Unlike AE2, which plans each craft on
its own as it starts, the plan counts the blocks against the same stock,
one after another: two blocks that need the same plates aren't both
counted as having them, which is what happens when all the crafts start at
once and one of them comes up short.

**3D view** shows the multiblock as you've configured it, block by block,
with the game's textures: change a coil or the length and it follows. Drag
to turn it, and scroll or pinch to zoom. The slider below it hides the
layers above the one you pick, to see inside. Blocks are drawn with the
geometry and textures the game draws them with, the controller's front
face included, and glass, coils and casings join up with their neighbours
as they do in the game. Animated textures are still.

On desktop, the preview stays open beside the materials. It grows modestly
for longer lists, with a height limit; the materials scroll independently.
The quantity and request controls stay visible below. Before the materials
column becomes too narrow for readable names, the shorter preview stacks
above the materials, and the content scrolls above the fixed actions.
Only this stacked layout has a **3D view** toggle;
the page remembers whether you collapsed it there. Its **Structure preview**
toolbar stays visible so you can reopen it. Multiblocks without a layout
have no preview toolbar.

The counts come from building each multiblock in the game when the game data
is made, the way NEI's multiblock preview does (see
[Bundle format](../tools/icon-export/README.md#bundle-format)). A
multiblock whose structure isn't built with StructureLib has no kit.

## Batches

A batch is several items to request together. Requested one at a time,
AE2 plans each craft on its own, against what's in storage as it starts:
two components that need the same circuits can each look fine and one
then comes up short, and nothing one leaves over goes to the other. A
batch is planned as one job instead, the way a
[multiblock kit](#multiblock-kits) is, so what the items share is made
once.

Operators and admins open it with **Batch** in the Network tab, which
shows how many items it holds. Add items there by searching for anything
the network can craft, or with **Add to batch**:

- in an item's craft dialog, which adds the amount typed in Quantity
  instead of requesting it;
- in a multiblock kit, which adds the blocks Request would ask for, each
  marked "from *multiblock* kit".

The message that confirms an add has **Open batch**, to go straight to
it from whichever tab you're on.

Adding an item that's already there adds the amounts up. Change an
amount in its **Craft** box (mB for a fluid), or remove the item with
**×**; **Clear** empties the batch. The batch is kept for your account
until you request it, so it's there from another browser too, and
**In network** is from the last scan. Items with NBT variants can't go
in a batch: request those on their own.

**Review & request** shows the [crafting plan](#requesting-and-cancelling-crafts)
for everything together, then **Request as one job** starts it, through
the [kit interface](in-game.md#kit-interface). The job shows on the Crafts
tab as making "*first item* batch kit" (or "… batch kit #2" while another
is running), with the first item's icon, and the items reach the network
together when it's done. As with a kit, AE2 uses what's in storage first,
so all of each item's stock goes into the job and comes back with it. The
plan counts it that way: an item in the batch that another one also needs
is crafted for that one too, not taken from the stock the job holds.

Tick **Craft each item separately** to queue each item as its own craft
instead, each in the network as soon as it's done. Without a kit
interface that's the only way, and the box says so. The page remembers
the choice.

A batch made as one job needs at least one item (its job is named after
one), and fluids in it need a `craft_monitor.lua` from this version on;
an older one says so, and the items can still be requested separately.
An item the network has no pattern for has to be removed first.

## Stock rules

Set them in an item's popup on the Network tab. Every rule is checked after
each full network scan, and after a quicker check of just the rules' items
that `network_browser.lua` makes every `WATCH_INTERVAL_SECONDS` (1 minute by
default) in between.

- **Alert me below N** — any signed-in user. You get one notification when the
  item drops below N, and another only after it has been back at or above N.
  Alerts are your own; other users don't see them.
- **Keep at least N, refill to M** — operators and admins, craftable items
  only (so not essentia, which OpenComputers can't ask AE2 to make). When
  the item drops below N, the server requests a craft of
  (M − current) and AE2 plans it like any other request. There's one target
  per item for the whole base.

A target holds off while a craft for it is already under way: its own request
waiting on the game, a CPU busy making the item, or a job that finished making
it during the scan. A job started with **Ignore missing** stops counting once
nothing in it has moved for `CRAFT_STALL_SECONDS` (10 minutes by default),
since it may wait for its ingredients for days. A target only starts a craft while more than
`AUTOCRAFT_KEEP_IDLE_CPUS` crafting CPUs are idle, so some stay free for
requests made by hand. When CPUs are short, the emptiest items go first. If a
craft fails (usually missing ingredients), the target waits
`AUTOCRAFT_RETRY_SECONDS` before asking again, and anyone with an alert on
that item is notified.

Auto-crafts aren't pinned for anyone. They show with an **Auto** badge on their
CPU card and in Recent crafts, and as "Auto request" in an admin's view of the
user who last saved the target.

When any rules exist, a **Stock rules** list sits above the Network tab's
item grid. It shows each rule with the item's current amount and status
(ok, low, craft requested, crafting, waiting for a free CPU, craft failed).
Click a row to open that item. Grid cells with a rule carry a bell (alert) or
circular-arrows (target) badge, tinted red while low, and the item's chart
draws each threshold as a dashed line.

## AI assistants

The server is also an [MCP](https://modelcontextprotocol.io) server, so an AI
assistant can answer questions about the base ("what's been draining fastest
this week?", "why is the craft on M00 slow?", "what's missing to make 64 of
these?") and act on them ("craft 64 of those", "keep 4k of every circuit up
to IV"). Its address is your page's address with
`/mcp` on the end, e.g. `https://monitor.example.com/mcp`; operators and
admins can copy it from **Settings (⚙) → MCP server**.

The assistant acts as you: it signs in with your account, sees what you see,
and can only change what your [role](server.md#user-accounts) can.

**claude.ai, the Claude apps, or another app that connects by URL:** add a
custom connector with the `/mcp` address. The app sends you to this server's
**Connect** page: sign in with your access token if you aren't already,
check which app is asking, and click **Allow**. The server must be reachable
from the internet over HTTPS for claude.ai (see
[Exposing it beyond your LAN](server.md#exposing-it-beyond-your-lan)); one
on your LAN only works with apps running on your own computer. Apps that show
a connector's icon get the monitor's own (in `ICON_COLOR`, if set); one added
before the server sent it may keep a blank one until you remove and re-add it.

**[Claude Code](https://claude.com/claude-code):** add the server, then run
`/mcp` in Claude Code and pick it to sign in the same way:

```bash
claude mcp add --transport http gtnh https://monitor.example.com/mcp
```

Or skip the sign-in page and give it your access token, as with any MCP
client that can send a header:

```bash
claude mcp add --transport http gtnh https://monitor.example.com/mcp \
  --header "Authorization: Bearer gcm_tok-..."
```

Anyone holding the token can use it as you, so keep it out of shared config
files, and use **New token** in Manage users if it leaks.

An app connected through the Connect page shows under its user in
**Manage users** ("App: Claude · connected Nov 4 · used 5 minutes ago"),
where an admin can **Disconnect** it. Revoking the token you signed in with,
or **New token**, disconnects it too.

What it can look at:

| Tool | What it answers |
|---|---|
| `search_items` | Items, fluids and essentia by name ([NEI-style search](#search)), with amounts |
| `get_item` | One item: amount, trend, tooltip, stock rules, the CPUs making it |
| `item_history` | An item's amount over the last hour to its whole history |
| `inventory_changes` | What's being used up or piling up over a day or a week |
| `current_crafts` | Each CPU's job and progress, and which are idle |
| `craft_job` | A running job's steps, held-up ones first, with the machines holding them up |
| `craft_history` | Jobs that ended |
| `craft_stats` | Totals, most crafted items, CPU use, slowest machines |
| `plan_craft` | The [crafting plan](#requesting-and-cancelling-crafts) for an amount of an item, or for several planned together as a [batch](#batches) |
| `stock_rules` | Keep-in-stock targets and your alerts |
| `power` | Stored EU over time and its trend |
| `find_recipes` | How the game makes an item, or what it's used for (the recipe book's Uses): supported crafting-table, furnace and GregTech recipes for your GTNH version, one machine's at a time if asked, with a link that opens them in the recipe book |
| `game_item` | Any item's tooltip, including a multiblock's structure (its shift tooltip) |
| `multiblock_kit` | Every block a multiblock is built from, for the coils, glass or size asked for, with the network's stock |
| `base_patterns` | How your base makes an item: its patterns and the machines they're in |
| `pattern_check` | After a GTNH update, the patterns it broke (operators, as on the page) |

| `request_status` | Whether a craft request or cancel went through, and on which CPU |

What it can change:

| Tool | What it does | Who |
|---|---|---|
| `set_stock_alert`, `remove_stock_alert` | Your own [low-stock alerts](#stock-rules) | Anyone signed in |
| `set_stock_target`, `remove_stock_target` | The base's keep-in-stock targets | Operators, admins |
| `request_craft` | Asks AE2 for an amount of an item, like **Craft** on the page | Operators, admins |
| `request_batch` | Asks AE2 for several items as one job, like a [batch](#batches) on the page (it doesn't use or change your batch) | Operators, admins |
| `cancel_craft` | Cancels a CPU's job, like **Cancel** on the page | Operators, admins |

`find_recipes` reports what the installed game data covers. New bundles include
supported crafting-table and furnace recipes alongside GregTech; older bundles
contain only GregTech. Crafting recipes come first, then furnace recipes, then
GregTech recipes ordered by absolute EU/t and duration. A crafting slot lists
alternative ingredients, with at most 16 shown and the full alternative count.
Those are choices for that slot, not ingredients to supply together.

Recipe identity uses item ID and damage. NBT variants and custom matching rules
can be approximate; dynamic recipes such as NBT-dependent Shulker conversions
remain limited. Format-3 bundles include Assembly Line research and labelled NEI
displays for additional handlers, including AE2 inscriber and supported Thaumcraft
recipes. Their captured requirements accompany the result; displays may omit
dynamic costs or conditions and should be checked in game.
The tool reports approximation flags and export coverage, so an empty result
means the bundle has no supported recipe for it, not that it cannot be made.
The [pattern check](#pattern-check) continues to compare only GregTech recipes.

`request_craft` and `request_batch` work out the crafting plan first. If ingredients are
missing it doesn't start, and tells the assistant what's missing; it only
starts anyway when asked to again with `force`. It also doesn't start when
the base is already getting the item (a request waiting for the game, a CPU
making it, a keep-in-stock refill on its way), unless asked again with
`allow_duplicate`, so a retry can't make a second craft. There's no fixed
limit on the amount, since what's sensible depends on the item. Instead, the
tools tell the assistant to confirm the item and amount with you, and apps
such as Claude ask before running anything that changes the game.

`cancel_craft` only cancels the job the assistant saw: if the CPU has
started another one since, nothing happens. `current_crafts` says who asked
for each job the server started (a user, or a keep-in-stock target), so the
assistant can ask before cancelling someone else's. While `craft_monitor.lua`
isn't reporting, both refuse, since the game would never see them.

Requests and cancels show in your [history](server.md#user-accounts) like
ones made on the page, marked **Assistant**, and an accepted request pins
its CPU for you.

`search_items` uses the [search syntax](#search). When a plain query finds
nothing, it tries again allowing for words joined or split differently
("inconel625") and small typos ("tungstenstel"), and says the results are
approximate.

`find_recipes` and `game_item` read the game data of the GTNH version set on
the Game data page, so they need one set. They cover GregTech machine
recipes, not crafting-table ones.

Answers are only as fresh as the game's last report, the same as the page's.

### Ready-made prompts

The server also offers prompts: requests worded to get a thorough answer to
a common question, which you pick instead of typing. In Claude Code they're
slash commands (`/mcp__gtnh__base_report`, with your server's name in place
of `gtnh`). Other apps that support MCP prompts list them with the
connector.

| Prompt | What you get |
|---|---|
| `base_report` | Power, crafting, what's running low and what needs attention |
| `slow_craft` | Why a job is slow: the machine holding it up and where it is (give a CPU, or leave it out for the longest-running job) |
| `restock_check` | What's running low, how each item is kept up now, and what the assistant would do, without changing anything |
| `update_check` | After a GTNH update: the patterns it broke, by machine, with what to change (operators) |

### What the assistant is told

When an assistant connects, the server gives it instructions, which apps
such as Claude add to what the model is told:

- how to use the tools well: find items first, plan before crafting, read
  a plan's rows, confirm before changing anything
- what GTNH's units and tiers mean
- that AE2 picks the CPU for a craft, so there's nothing to choose
- that much of a base is kept stocked by things this server can't see
  (Level Maintainers, passive production), so it checks how an item is
  made before suggesting a keep-in-stock target
- a snapshot of the base as it connects: who's signed in and what their
  role can change, the GTNH version, how many CPUs are busy, when the
  network was last scanned, whether patterns and power are reporting

**House rules.** Admins can add their own, in **Settings (⚙) → AI
assistant**. Every assistant that connects afterwards gets them, so use
them for what's true of this base. For example:

- "Plasmas and the Infinity Catalyst are kept by Level Maintainers: never
  add keep-in-stock targets for them."
- "CPU M00 is for fusion crafts: don't cancel jobs on it."
- "Ask in Discord before requesting anything over 1M EU/t."

House rules can't give an assistant more than its user's role allows: the
tools check the role either way. The same dialog shows the latest tool
calls assistants made (who, which tool, with what), which helps when an
assistant does something odd.

## Limitations

- Crafting status is only as fresh as `POLL_SECONDS` (5 s by default) plus the
  page's 1 s refresh. Requests and cancellations wait for the next poll from
  the game.
- Progress counts steps, not crafting time, since recipe durations aren't
  available. A job with one slow step and 63 quick ones shows as nearly done
  once the 63 are made. Its time left is only as good as earlier crafts of
  the item: the first time, it comes from the pace, and comes out short.
- The game doesn't show OpenComputers inside a machine, so "nothing back
  from its machine" can't tell a stopped machine from a long recipe, and
  which interface holds a step's items is a guess when several have its
  pattern. Two interfaces on one machine are only taken as one when they
  share a name and touch a common block.
- On a CPU without a Crafting Monitor, a job that starts right after
  another ends looks like the same job, so a pin carries over to it. The
  same goes for two back-to-back jobs making the same item on any CPU.
- Stock rules react within `WATCH_INTERVAL_SECONDS` (1 minute by default).
  AE2 picks the CPU for each craft itself, so the idle-CPU limit is checked
  when a craft is requested, not enforced while it runs.
- The pattern check only knows GregTech's recipe maps (GT++, bartworks
  and the other GregTech addons included). It compares what a pattern
  matched before with what matches now, so a pattern that never matched a
  GregTech recipe isn't checked, and a new, cheaper way to make something
  your patterns make doesn't show.
  It also needs game data built with recipes: versions built before that
  can't be compared until they're rebuilt.
- With HTTP disabled in the Minecraft server's OpenComputers config, nothing works. The
  only alternative is an in-game display.
