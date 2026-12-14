"""Production: how much of an item came in and went out over a period,
per second / minute / hour, from its recorded amounts (store.items
history), and the items someone asked to measure closely ("meters").

What's recorded is the amount at each reading, so `made` is the sum of
the rises between readings and `used` the sum of the falls. Anything
made and used between two readings cancels out, so both are at least
what's shown; the net change is exact. Measured items are read on every
watched-items check (stock.watch_list(), WATCH_INTERVAL_SECONDS in
network_browser.lua, a minute by default) as well as every full scan;
the rest only on full scans.

Meters live under one key in app.db's settings table, as the meteor
config does: no schema change."""

import threading
import time

from gcm import inventory, state, store

PERIOD_SECONDS = {
    "10m": 600,
    "30m": 1800,
    "1h": 3600,
    "6h": 6 * 3600,
    "day": 86400,
    "week": 7 * 86400,
}
DEFAULT_PERIOD = "1h"

# A rate over less than this mostly measures when the readings fell.
MIN_SECONDS = 60

SETTINGS_KEY = "production_meters"
MAX_METERS = 50

# The Production list over a fixed period, by period; it only moves
# with a reading.
TOP_CACHE_SECONDS = 30
_top_cache = {}
_lock = threading.Lock()


def reset():
    """Forgets cached lists (tests)."""
    with _lock:
        _top_cache.clear()


# ---------------------------------------------------------------- periods

def window(period=None, start=None, end=None, now=None):
    """(start, end, period name or None) from a period name, or from
    start/end times (epoch seconds; end defaults to now). Raises
    ValueError with what's wrong."""
    now = time.time() if now is None else now
    if start is not None:
        try:
            start = float(start)
            end = now if end in (None, "") else float(end)
        except (TypeError, ValueError):
            raise ValueError("from and to must be times in seconds") from None
        end = min(end, now)
        if end - start < MIN_SECONDS:
            raise ValueError(f"the period must be at least {MIN_SECONDS} seconds long and not in the future")
        return start, end, None
    period = period or DEFAULT_PERIOD
    if period not in PERIOD_SECONDS:
        raise ValueError(f"period must be one of {', '.join(PERIOD_SECONDS)}")
    return now - PERIOD_SECONDS[period], now, period


def _rates(amount, seconds):
    if not seconds or seconds < MIN_SECONDS:
        return None
    per_second = amount / seconds
    return {"per_second": per_second, "per_minute": per_second * 60, "per_hour": per_second * 3600}


def summary(made, used, start, end, first_at=None, changes=0):
    """The shape every answer uses for one item's flow."""
    begin = max(start, first_at) if first_at is not None else start
    seconds = end - begin
    return {
        "from": begin,
        "to": end,
        "seconds": seconds,
        "made": made,
        "used": used,
        "net": made - used,
        "changes": changes,
        "rates": {
            "made": _rates(made, seconds),
            "used": _rates(used, seconds),
            "net": _rates(made - used, seconds),
        },
    }


def flow(rows, start, end):
    """summary() of (recorded_at, size) rows (ascending; the first one may
    be the amount held at `start`, as store.items.history() gives it),
    over (start, end]. None without a reading at or before `end`."""
    rows = [r for r in rows if r[0] <= end]
    if not rows:
        return None
    made = used = 0
    changes = 0
    for (_, before), (t, after) in zip(rows, rows[1:], strict=False):
        if t <= start:
            continue
        changes += 1
        if after > before:
            made += after - before
        else:
            used += before - after
    first_at = rows[0][0] if rows[0][0] > start else None
    return summary(made, used, start, end, first_at, changes)


# ---------------------------------------------------------------- readings

def reading_interval(key, watched=None):
    """{watched, every_seconds}: how often an item's amount is read now -
    every watched-items check for a measured (or stock-rule) item, else
    every full scan (its interval plus how long the last one took).
    every_seconds is None while the scripts haven't said."""
    if watched is None:
        watched = _base(key) in watched_identities()
    with state.network_lock:
        net = state.network
        scan = net["scan_interval_seconds"]
        took = net["last_scan_seconds"] or 0
        watch = net["watch_interval_seconds"]
    full = scan + took if scan else None
    if watched and watch:
        return {"watched": True, "every_seconds": min(watch, full) if full else watch}
    return {"watched": bool(watched), "every_seconds": full}


def _base(key):
    """An item key without its NBT variant: a check reads every variant."""
    return "|".join(key.split("|")[:4])


def watched_identities():
    """Base keys (see _base) read between full scans: meters and stock rules."""
    out = {_base(k) for k in meter_keys()}
    for rule in [t for t in store.stock.targets() if t["enabled"]] + store.stock.all_alerts():
        out.add(store.items.item_key(rule["mod"], rule["internal"], rule["damage"], rule["kind"]))
    return out


# ---------------------------------------------------------------- one item

def item(key, start, end):
    """One item's flow over (start, end], with its name and how often
    it's read; None when nothing was ever recorded for it."""
    rows = store.items.history(key, start)
    result = flow(rows, start, end)
    if result is None:
        return None
    entry = inventory.describe(key)
    name = entry.get("name") if entry else store.items.last_recorded(key)[0]
    current = entry.get("size") if entry else None
    return {"item": key, "name": name, "current": current, **result, "reading": reading_interval(key)}


# ---------------------------------------------------------------- every item

SORTS = ("made", "used", "net")


def top(start, end, sort="made", limit=50, period=None):
    """Items that changed in (start, end], sorted by how much came in
    (made), went out (used) or the net change (biggest either way)."""
    if sort not in SORTS:
        sort = "made"
    now = time.time()
    _, _, version = inventory.stock_levels()
    cache_key = (period, sort) if period else None
    if cache_key:
        with _lock:
            hit = _top_cache.get(cache_key)
        if hit and hit[0] == version and now - hit[1] < TOP_CACHE_SECONDS:
            return hit[2][:limit], hit[3]
    with state.network_lock:
        by_key = {store.items.key_of(it): it for it in state.network["items"]}
    rows = []
    for key, (made, used, first_at, changes) in store.items.flows(start, end).items():
        if not made and not used:
            continue
        entry = by_key.get(key)
        rows.append({
            "item": key,
            "name": entry.get("name") if entry else None,
            "kind": (entry or {}).get("kind") or key.split("|")[3] or "item",
            "icon": (entry or {}).get("icon"),
            "current": entry.get("size") if entry else None,
            **summary(made, used, start, end, first_at if first_at > start else None, changes),
        })
    if sort == "net":
        rows.sort(key=lambda r: -abs(r["net"]))
    else:
        rows.sort(key=lambda r: -r[sort])
    missing = [r for r in rows[:limit] if r["name"] is None]
    for r in missing:  # gone from the network: its last recorded name
        r["name"] = store.items.last_recorded(r["item"])[0]
    total = len(rows)
    if cache_key:
        with _lock:
            _top_cache[cache_key] = (version, now, rows, total)
    return rows[:limit], total


# ---------------------------------------------------------------- meters

def meters():
    """[{item, started_at, by}], oldest first."""
    value = store.settings.load().get(SETTINGS_KEY)
    return [m for m in value if isinstance(m, dict) and isinstance(m.get("item"), str)] if isinstance(value, list) else []


def meter_keys():
    return [m["item"] for m in meters()]


def identity(key):
    """(mod, internal, damage, kind, variant) of an item key."""
    parts = key.split("|", 4)
    if len(parts) < 4 or not parts[1]:
        raise ValueError("not an item key")
    mod, internal, damage, kind = parts[:4]
    if damage != "":
        try:
            damage = int(damage)
        except ValueError:
            pass
    return mod or None, internal, None if damage == "" else damage, kind or "item", (parts[4] if len(parts) == 5 else None)


def start_meter(key, by=None, now=None):
    """Starts (or restarts) measuring an item from now. Returns the meter,
    or raises ValueError."""
    identity(key)
    now = time.time() if now is None else now
    current = [m for m in meters() if m["item"] != key]
    if len(current) >= MAX_METERS:
        raise ValueError(f"at most {MAX_METERS} items can be measured at once - stop one first")
    meter = {"item": key, "started_at": now, "by": by}
    store.settings.save({SETTINGS_KEY: current + [meter]})
    return meter


def stop_meter(key):
    """Stops measuring an item; returns whether it was being measured."""
    current = meters()
    kept = [m for m in current if m["item"] != key]
    if len(kept) == len(current):
        return False
    store.settings.save({SETTINGS_KEY: kept})
    return True


def meter_report(now=None):
    """Every meter with its flow since it started and over the last 10
    minutes."""
    now = time.time() if now is None else now
    out = []
    for m in meters():
        since = item(m["item"], m["started_at"], now)
        recent = item(m["item"], max(m["started_at"], now - PERIOD_SECONDS["10m"]), now)
        entry = inventory.describe(m["item"])
        out.append({
            **m,
            "name": (since or {}).get("name") or (entry or {}).get("name"),
            "icon": (entry or {}).get("icon"),
            "kind": identity(m["item"])[3],
            "current": (entry or {}).get("size"),
            "since_start": since and {k: since[k] for k in ("from", "to", "seconds", "made", "used", "net", "changes", "rates")},
            "last_10m": recent and recent["rates"],
            "reading": reading_interval(m["item"], watched=True),
        })
    return out
