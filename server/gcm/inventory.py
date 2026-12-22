"""The ME network inventory fed by oc/network_browser.lua: the scan
protocol that builds each snapshot, its persistence and restart
reload, item lookups, and per-item quantity history. The live snapshot
itself is in gcm/state.py; the HTTP side is routes/network.py."""

import hashlib
import logging
import random
import secrets
import sys
import threading
import time

from gcm import charts, config, icons, nbt, rates, recipe_index, state, store

log = logging.getLogger(__name__)


def start_scan(scan_interval_seconds=None):
    """Begins a new scan, discarding any unfinished one, and returns its
    token. scan_interval_seconds: network_browser.lua's, if it said."""
    with state.network_lock:
        state.network_buffer.clear()
        state.network_tag_buffer.clear()
        state.network["in_progress"] = True
        state.network["scan_started_at"] = time.time()
        state.network["chunks_received"] = 0
        state.network["scan_interval_seconds"] = state.reported_interval(scan_interval_seconds)
        token = secrets.token_hex(8)
        state.network["current_scan_token"] = token
    return token


# An item id with at least this many stacks in the last scan gets a
# getItemsInNetworkById() call of its own (scan/start's heavy_ids):
# network_browser.lua holds a call's whole result in memory, and ids
# whose stacks differ only in NBT (bees, seeds, enchanted books, tools)
# have one variant in the game data, so the catalog's breaks (see
# gamedata.CATALOG_CALL_VARIANTS) group them with 99 other ids.
HEAVY_ID_STACKS = 200


def heavy_ids():
    """"mod:internal" of each item id with HEAVY_ID_STACKS or more stacks
    in the live snapshot, sorted."""
    with state.network_lock:
        items = state.network["items"]
    counts = {}
    for item in items:
        if item.get("kind") == "item" and item.get("mod"):
            item_id = f"{item['mod']}:{item.get('internal')}"
            counts[item_id] = counts.get(item_id, 0) + 1
    return sorted(item_id for item_id, n in counts.items() if n >= HEAVY_ID_STACKS)


def _is_current_scan_locked(token):
    """True if token belongs to the currently active scan. Caller holds
    state.network_lock."""
    current = state.network.get("current_scan_token")
    return bool(current) and token == current


# A stack's names, kept once each however many stacks and patterns name
# them: each JSON batch parses its own copy of "gregtech" and
# "gt.metaitem.01", and a scan and the one it replaces are alive at once.
# A third of a big base's pattern list, a quarter of its network items.
INTERNED = ("mod", "internal", "kind", "name")


def intern_names(stack):
    for field in INTERNED:
        value = stack.get(field)
        if type(value) is str:
            stack[field] = sys.intern(value)


def assign_variant(item):
    """Gives an item with NBT its variant: a short id that, with mod,
    internal and damage, keys it apart from its item id's other NBT
    variants (one crop's seeds, bees of one species...), the way AE2
    keeps them in separate slots. Derived from the NBT itself when
    network_browser.lua sent it (hex `tag`, which needs
    allowItemStackNBTTags on in OpenComputers.cfg), else from the label -
    which still splits seeds by crop and bees by species, just not by
    stats. Also sets variant_name when the NBT says something readable
    about what sets this stack apart. Items without NBT get neither, and
    keep the key they had before variants existed. Strips the transport-
    only fields either way; returns the tag (hex) if it was usable, else
    None."""
    has_tag = item.pop("hasTag", False)
    tag_hex = item.pop("tag", None)
    item.pop("tag_too_large", None)
    if not has_tag or item.get("kind") in ("fluid", "essentia"):
        return None
    if isinstance(tag_hex, str) and tag_hex:
        try:
            root = nbt.parse_hex(tag_hex)
        except nbt.NbtError as e:
            log.debug("unreadable NBT on %s:%s: %s", item.get("mod"), item.get("internal"), e)
        else:
            item["variant"] = nbt.canonical_hash(root)
            species = recipe_index.species_id(nbt.genome_species(root))
            if species:
                # Its recipe-book key: mod:internal:damage#species.
                item["species"] = species
            name = nbt.describe(root)
            if name:
                item["variant_name"] = name
            return tag_hex.lower()
    label = str(item.get("name") or "")
    item["variant"] = "L" + hashlib.sha256(label.encode("utf-8")).hexdigest()[:11]
    return None


def merge_variants(items):
    """Folds stacks that share a key into one, sizes summed - only
    possible for label-derived variants, where AE2's separate stacks
    look identical to us. Then, where several variants still share a
    label and variant_name doesn't tell them apart, suffixes a short id
    so the grid never shows two indistinguishable entries."""
    merged = {}
    for it in items:
        key = store.items.key_of(it)
        existing = merged.get(key)
        if existing is None:
            merged[key] = it
        else:
            existing["size"] = (existing.get("size") or 0) + (it.get("size") or 0)
            existing["isCraftable"] = bool(existing.get("isCraftable") or it.get("isCraftable"))

    by_label = {}
    for it in merged.values():
        if it.get("variant"):
            by_label.setdefault((it.get("mod"), it.get("internal"), it.get("name")), []).append(it)
    for group in by_label.values():
        if len(group) < 2:
            continue
        names = [it.get("variant_name") for it in group]
        for it in group:
            name = it.get("variant_name")
            if not name or names.count(name) > 1:
                short = "#" + it["variant"][-4:]
                it["variant_name"] = f"{name} {short}" if name else short
    return list(merged.values())


def add_batch(token, items):
    """Buffers one batch of scanned items. Returns (buffered item count,
    chunks received so far), or None if the batch belongs to a scan
    that isn't the active one - see finish_scan() for why - or would take
    the scan past MAX_SCAN_ITEMS, which ends it."""
    tags = {}
    for it in items:
        intern_names(it)
        tag = assign_variant(it)
        if tag:
            tags[store.items.key_of(it)] = tag
    items = icons.attach_item_icons(items)
    with state.network_lock:
        if not _is_current_scan_locked(token):
            return None
        if len(state.network_buffer) + len(items) > config.MAX_SCAN_ITEMS:
            # Ended rather than truncated: a partial scan would record
            # everything it left out as gone.
            state.network_buffer.clear()
            state.network_tag_buffer.clear()
            state.network["abandoned_scan_token"] = token
            state.network["current_scan_token"] = None
            state.network["in_progress"] = False
            state.network["scan_started_at"] = None
            state.network["last_rejected"] = {
                "at": time.time(),
                "reason": f"over {config.MAX_SCAN_ITEMS} items (MAX_SCAN_ITEMS)",
            }
            log.warning("Abandoned a network scan past MAX_SCAN_ITEMS=%s", config.MAX_SCAN_ITEMS)
            return None
        state.network_buffer.extend(items)
        state.network_tag_buffer.update(tags)
        state.network["chunks_received"] += 1
        return len(state.network_buffer), state.network["chunks_received"]


def scan_error(v):
    """The last error a scan's script says it hit, as scan/finish and
    patterns/finish carry it: text, capped as the agents' errors are, or
    None (older scripts send none)."""
    if not isinstance(v, str):
        return None
    return v.strip()[:300] or None


def incomplete_reason(received, sent, errors, last_error):
    """Why a scan was turned away, for the log, the script and the
    Status card."""
    text = f"incomplete ({received}/{sent} chunks, {errors} errors)"
    return f"{text}, last: {last_error}" if last_error else text


def finish_scan(token, chunks_sent, total_errors, last_error=None):
    """Ends the scan: promotes its buffer to the live snapshot if the
    scan is provably complete, then records history and persists the
    snapshot. Returns the response body for network_browser.lua.
    last_error is the script's own account of what went wrong, if it
    sent one (see scan_error())."""
    with state.network_lock:
        # Primary defense #1: does this scan/finish actually belong to
        # the scan this process currently thinks is active? A structural
        # check, not a heuristic - it directly answers "is this data
        # really from a complete, uninterrupted scan cycle" rather than
        # guessing from how much data showed up. Catches a server
        # restart mid-scan (a fresh process has no memory of any
        # previously-issued token, so nothing from the old scan can ever
        # match) AND a newer scan overlapping the tail of an older one on
        # the SAME process with no restart at all (start_scan() always
        # mints a brand new token, immediately invalidating whatever the
        # previous scan was using).
        if not _is_current_scan_locked(token):
            state.network["in_progress"] = False
            state.network["scan_started_at"] = None
            if not token or token != state.network["abandoned_scan_token"]:
                state.network["last_rejected"] = {"at": time.time(), "reason": "stale scan token"}
            log.warning(
                "Rejected scan/finish: stale or missing scan_token - the server "
                "likely restarted mid-scan, or a newer scan already started. "
                "Keeping the previous snapshot."
            )
            return {
                "ok": False,
                "error": "stale_scan_token",
                "item_count": state.network["item_count"],
            }

        # Primary defense #2: did every chunk network_browser.lua
        # attempted to send actually arrive, and did nothing else go
        # wrong along the way? chunks_received is counted independently
        # HERE, server-side, from real accepted scan/batch calls - never
        # just trusted from whatever Lua claims - and compared against
        # chunks_sent, which Lua increments on every attempt (success OR
        # failure, before the outcome is even known - counting only
        # successes would let a failed POST silently vanish from both
        # sides' tallies, defeating the whole check). total_errors
        # (already tracked end-to-end in run_scan() for its own debug
        # logging, just never sent before now) catches the other place
        # data can go missing that a chunk-count comparison alone can't
        # see at all: a getItemsInNetworkById() call failing outright
        # for some candidate batch never produces a chunk to send in the
        # first place, so there's nothing for a transit-only check to
        # notice as lost.
        #
        # This replaces an earlier retention-fraction heuristic (reject
        # if the scan came back under some % of the last snapshot's
        # size) that was deliberately removed: arbitrary threshold,
        # genuinely no way to pick a number that's simultaneously loose
        # enough to accept a real, deliberate mass removal and tight
        # enough to reliably catch a partial scan - and it could get
        # permanently stuck rejecting a legitimate smaller network
        # forever, since a correctly-tokened, complete-but-smaller scan
        # would just keep getting compared against the same stale,
        # larger snapshot it could never update past. This mutual-
        # verification approach has no threshold to tune at all: a
        # scan is either provably complete or it isn't, and a genuine
        # mass removal - every query and POST succeeding, zero errors,
        # counts matching - is correctly accepted rather than guessed at.
        chunks_received = state.network["chunks_received"]
        if (
            chunks_sent is None
            or total_errors is None
            or total_errors != 0
            or chunks_received != chunks_sent
        ):
            state.network["in_progress"] = False
            state.network["scan_started_at"] = None
            reason = incomplete_reason(chunks_received, chunks_sent, total_errors, scan_error(last_error))
            state.network["last_rejected"] = {"at": time.time(), "reason": reason}
            log.warning(
                "Rejected a network scan as %s - keeping the previous snapshot rather than "
                "recording every missing item as vanished.",
                reason,
            )
            return {
                "ok": True,
                "item_count": state.network["item_count"],
                "rejected": True,
                "reason": f"{reason} - discarded",
            }

        old_items = state.network["items"]
        new_items = merge_variants(state.network_buffer)
        state.network["items"] = new_items
        state.network["tags"] = dict(state.network_tag_buffer)
        state.network["item_count"] = len(new_items)
        state.network["updated_at"] = time.time()
        if state.network["scan_started_at"]:
            state.network["last_scan_seconds"] = state.network["updated_at"] - state.network["scan_started_at"]
        state.network["in_progress"] = False
        state.network["is_reconstructed"] = False  # this is a real, live scan now
        state.network["crash"] = None  # scanning works again
        item_count = state.network["item_count"]

    # Outside the lock - a SQLite write shouldn't hold up anyone reading
    # the live snapshot at the same moment. Both wrapped defensively -
    # neither is the actual scan result the website depends on (that's
    # already committed to state.network above), just best-effort
    # extras (history charts, restart recovery) - a failure in either
    # one is logged, not allowed to turn into a 500 that makes
    # network_browser.lua think the whole scan failed when it didn't.
    try:
        store.items.record_changes(old_items, new_items)
    except Exception as e:
        log.exception("item history recording failed (scan itself still succeeded): %s", e)
    try:
        _clear_legacy_variant_history(new_items)
    except Exception as e:
        log.exception("clearing pre-variant item history failed: %s", e)
    try:
        store.items.save_snapshot(new_items)
    except Exception as e:
        log.exception(
            "network snapshot persistence failed (scan itself still succeeded): %s", e
        )

    return {"ok": True, "item_count": item_count}


def record_crash(error, phase, free_memory):
    """network_browser.lua's report that an error killed its scan loop
    (it restarts after a short wait). Any scan under way died with it, so
    it's no longer in progress; the page shows the report until a scan
    finishes."""
    with state.network_lock:
        state.network_buffer.clear()
        state.network_tag_buffer.clear()
        state.network["in_progress"] = False
        state.network["scan_started_at"] = None
        state.network["current_scan_token"] = None
        state.network["crash"] = {
            "error": str(error or "unknown error")[:500],
            "phase": str(phase)[:200] if phase else None,
            "free_memory": free_memory if isinstance(free_memory, (int, float))
            and not isinstance(free_memory, bool) else None,
            "at": time.time(),
        }
    log.warning("network_browser.lua crashed during %r: %s", phase, error)


def _base_identity(item):
    """What a watched-items check asks AE2 for: an item id and damage
    (every NBT variant of it included), or a fluid's or aspect's name."""
    if item.get("kind") in ("fluid", "essentia"):
        return (item["kind"], item.get("internal"))
    return ("item", item.get("mod"), item.get("internal"), item.get("damage"))


def checked_identities(checked):
    """The {items: [{name, damage}], fluids: [name], essentia: [tag]} a
    check reports it asked for, as _base_identity() tuples. Malformed
    entries are skipped."""
    out = set()
    for entry in (checked or {}).get("items") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        mod, _, internal = entry["name"].partition(":")
        if internal:
            out.add(("item", mod, internal, entry.get("damage")))
    for kind, field in (("fluid", "fluids"), ("essentia", "essentia")):
        for name in (checked or {}).get(field) or []:
            if isinstance(name, str):
                out.add((kind, name))
    return out


def apply_levels(checked, items, watch_interval_seconds=None):
    """A check of a few items between full scans (network_browser.lua
    asks for the stock rules' items every minute or so): every snapshot
    entry with a checked identity is replaced by what the check found -
    one it didn't find is gone, as in a full scan - and the changes are
    recorded as history. Everything else keeps its last full scan's
    numbers. Returns how many entries the check returned, or None while
    a full scan is under way (it will have newer numbers)."""
    covered = checked_identities(checked)
    tags = {}
    found = []
    for it in items:
        if not isinstance(it, dict):
            continue
        tag = assign_variant(it)
        if _base_identity(it) not in covered:
            continue  # not something that was asked for
        if tag:
            tags[store.items.key_of(it)] = tag
        found.append(it)
    found = merge_variants(icons.attach_item_icons(found))

    with state.network_lock:
        if state.network["in_progress"]:
            return None
        old_items = state.network["items"]
        replaced = [it for it in old_items if _base_identity(it) in covered]
        state.network["items"] = [it for it in old_items if _base_identity(it) not in covered] + found
        state.network["item_count"] = len(state.network["items"])
        replaced_keys = {store.items.key_of(it) for it in replaced}
        state.network["tags"] = {
            **{k: v for k, v in state.network["tags"].items() if k not in replaced_keys},
            **tags,
        }
        state.network["levels_at"] = time.time()
        state.network["watch_interval_seconds"] = state.reported_interval(watch_interval_seconds)

    # Best-effort extras, as in finish_scan().
    try:
        store.items.record_changes(replaced, found)
    except Exception as e:
        log.exception("item history recording failed for a watched-items check: %s", e)
    try:
        store.items.update_snapshot(replaced_keys, found)
    except Exception as e:
        log.exception("network snapshot update failed for a watched-items check: %s", e)
    return len(found)


def _clear_legacy_variant_history(items):
    base_keys = {
        store.items.item_key(it.get("mod"), it.get("internal"), it.get("damage"), it.get("kind"))
        for it in items
        if it.get("variant")
    }
    current = {
        store.items.key_of(it): (it.get("name"), it.get("size", 0))
        for it in items
        if not it.get("variant")
    }
    if store.items.clear_legacy_variant_history(base_keys, current):
        log.info("Cleared pre-variant history for %d items with NBT variants.", len(base_keys))


def load_snapshot():
    """Called once at server startup - seeds the live network state from
    whatever was last persisted, so the Network tab has SOMETHING to show
    immediately rather than sitting empty until the next real scan
    completes. Marks is_reconstructed=True; finish_scan() clears it the
    moment a real scan actually completes."""
    items, updated_at = store.items.load_snapshot()
    if not items:
        return

    # network_snapshot deliberately doesn't store an icon path - it's a
    # pure function of mod/internal/damage/label, always re-derivable,
    # so storing it separately would just be a cache that could drift if
    # icons_lookup.json itself ever changes between restarts. But that
    # means it has to be resolved HERE explicitly - live-scanned items
    # only ever get their icon attached inside add_batch(), a path
    # reconstructed items never go through, so without this call every
    # icon on a freshly-restarted server's grid would silently be
    # missing (confirmed as a real, reported bug, not a hypothetical).
    icons.attach_item_icons(items)

    with state.network_lock:
        state.network["items"] = items
        state.network["item_count"] = len(items)
        state.network["updated_at"] = updated_at
        state.network["is_reconstructed"] = True


def refresh_icons():
    """Re-resolves every icon in the live snapshot and any scan in
    progress, after the game data changed (gcm/gamedata.py). New icon paths
    also change the data version in /api/network's ETag, so open tabs
    re-fetch."""
    with state.network_lock:
        for item in state.network["items"] + state.network_buffer:
            item.pop("icon", None)
        icons.attach_item_icons(state.network["items"])
        icons.attach_item_icons(state.network_buffer)


def item_display_info(mod, internal, damage, kind, variant=None):
    """Returns (label, size, icon path) for link previews. Tries the live network
    snapshot first (freshest); falls back to item_history's most recent
    row if the item isn't currently in the snapshot (e.g. it dropped to
    genuinely zero stock and isn't craftable, so it's absent from the
    last scan entirely) - same fallback chain the frontend's history
    popup already relies on, just done server-side here."""
    with state.network_lock:
        for it in state.network["items"]:
            if (
                (it.get("mod") or None) == (mod or None)
                and it.get("internal") == internal
                and (it.get("damage") if it.get("damage") is not None else None)
                == (damage if damage is not None else None)
                and (it.get("kind") or "item") == (kind or "item")
                and (it.get("variant") or None) == (variant or None)
            ):
                return it.get("name"), it.get("size"), it.get("icon")

    label, size = store.items.last_recorded(store.items.item_key(mod, internal, damage, kind, variant))
    return label, size, icons.resolve_icon(mod, internal, damage, label, variant, kind)


def stock_levels():
    """({item key: size} from the live snapshot, when it was last fully
    scanned, a version that changes whenever any size can have: a full
    scan or a check of the watched items)."""
    with state.network_lock:
        items = state.network["items"]
        updated_at = state.network["updated_at"]
        version = f"{updated_at}|{state.network['levels_at']}"
    return {store.items.key_of(it): it.get("size") or 0 for it in items}, updated_at, version


def describe(key):
    """The live snapshot's entry for an item key (name, icon...), or None."""
    with state.network_lock:
        items = state.network["items"]
    return next((it for it in items if store.items.key_of(it) == key), None)


# How many items some_craftable() looks at: the game polls it every
# second or so, so one that finds nothing is soon tried again.
CRAFTABLE_SAMPLE = 200


def some_craftable():
    """A random item the last scan found craftable, as a craft request
    names one ({kind, mod, internal, damage}), or None. Random, as a
    pattern may be gone since."""
    with state.network_lock:
        items = state.network["items"]
        for it in random.sample(items, min(CRAFTABLE_SAMPLE, len(items))):
            kind = it.get("kind") or "item"
            # Not an NBT variant: those need their tag to be found.
            if it.get("isCraftable") and not it.get("variant") and kind in ("item", "fluid"):
                return {"kind": kind, "mod": it.get("mod"), "internal": it["internal"], "damage": it.get("damage")}
    return None


def variant_tag(mod, internal, damage, kind, variant):
    """The NBT tag (hex) the last scan saw on this variant, or None."""
    if not variant:
        return None
    with state.network_lock:
        return state.network["tags"].get(store.items.item_key(mod, internal, damage, kind, variant))


HISTORY_RANGE_SECONDS = {
    "hour": 3600,
    "day": 86400,
    "week": 7 * 86400,
    "month": 30 * 86400,
    "lifetime": None,
}


HISTORY_MAX_POINTS = 800


def downsample_steps(rows, max_points=HISTORY_MAX_POINTS):
    """rows: list of (recorded_at, size), ascending. Unlike power's
    bucket-AVERAGING, this picks the LAST real recorded value in each
    bucket rather than an average - item quantity is a step function,
    so averaging would invent sizes that were never actually true at
    any real moment. Preserves genuine observed values instead."""
    n = len(rows)
    if n <= max_points:
        return rows
    bucket_size = n / max_points
    out = []
    i = 0.0
    while int(i) < n:
        start = int(i)
        end = min(n, max(start + 1, int(i + bucket_size)))
        out.append(rows[end - 1])
        i += bucket_size
    return out


def history(mod, internal, damage, kind, range_key, variant=None):
    """(range_key, rows, trend) of one item's quantity history for a
    chart range name: rows downsampled, trend (see rates.stock_trend)
    from the full ones. Unknown names mean "day"."""
    if range_key not in HISTORY_RANGE_SECONDS:
        range_key = "day"
    seconds = HISTORY_RANGE_SECONDS[range_key]
    now = time.time()
    since = None if seconds is None else now - seconds
    rows = store.items.history(store.items.item_key(mod, internal, damage, kind, variant), since)
    return range_key, downsample_steps(rows), rates.stock_trend(rows, now)


def day_chart_version(mod, internal, damage, kind, variant=None):
    """charts.version() of what an item's day chart draws: it changes when
    a change is recorded or one ages out of the day. The lead row
    store.items.history() prepends is left out - its time is the range
    start, which moves on every call."""
    since = time.time() - HISTORY_RANGE_SECONDS["day"]
    rows = store.items.history(store.items.item_key(mod, internal, damage, kind, variant), since)
    if rows and rows[0][0] == since:
        rows = rows[1:]
    return charts.version(rows)


CHANGE_RANGE_SECONDS = {"day": 86400, "week": 7 * 86400}

# Every open Network tab sorted by change asks again each minute, and the
# answer only moves with a scan - or, slowly, as the range slides on.
CHANGES_CACHE_SECONDS = 60
_changes_cache = {}
_changes_lock = threading.Lock()


def reset():
    """Forgets cached changes (tests)."""
    with _changes_lock:
        _changes_cache.clear()


def changes(range_key):
    """(range_key, {item key: {from, per_second, seconds_to_empty}}) for
    every item in the snapshot whose quantity differs from what it was
    at the start of the range (day or week; unknown names mean day) - or,
    for one first recorded since, from its first recorded quantity."""
    if range_key not in CHANGE_RANGE_SECONDS:
        range_key = "day"
    sizes, _, version = stock_levels()
    now = time.time()
    with _changes_lock:
        cached = _changes_cache.get(range_key)
    if cached and cached[0] == version and now - cached[1] < CHANGES_CACHE_SECONDS:
        return range_key, cached[2]
    since = now - CHANGE_RANGE_SECONDS[range_key]
    out = {}
    for key, (when, before) in store.items.changed_since(since).items():
        current = sizes.get(key)
        if current is None or current == before:
            continue
        trend = rates.stock_trend([(when, before), (now, current)], now)
        out[key] = {
            "from": before,
            "per_second": trend and trend["per_second"],
            "seconds_to_empty": trend and trend["seconds_to_empty"],
        }
    with _changes_lock:
        _changes_cache[range_key] = (version, now, out)
    return range_key, out
