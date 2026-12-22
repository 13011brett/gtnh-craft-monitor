"""Stock rules: per-user low-stock alerts (a push when an item drops
below a threshold) and the base's keep-in-stock targets (an AE2 craft
request when it does). Checked after every accepted network scan, and
after network_browser.lua's quicker checks of just the rules' items
between scans (see watch_list()). The
rules themselves are stored by gcm/store/stock.py; routes/stock.py
edits them.

Only the game's numbers are trusted: nothing here runs between a full
scan or a check of the watched items and the next.

Alerts fire once when an item goes below their threshold, then stay
quiet until it's back at or above it.

A target below its keep-at-least amount asks for (refill_to - current),
unless a craft for it is already under way: its own request still
waiting on the game, a CPU busy making the item (unless that job is
waiting for ingredients it was told to ignore: tracking.waiting_cpus()),
or a job that finished making it since this scan began (the scan may not
have counted that output). Auto-crafts only start while more than
config.AUTOCRAFT_KEEP_IDLE_CPUS crafting CPUs are idle; when that can't
cover every low target, the emptiest go first. A target whose request
failed (usually missing ingredients) waits config.AUTOCRAFT_RETRY_SECONDS
before asking again."""

import logging
import math
import time

from gcm import charts, commands, config, icons, production, push, state, store, tracking, webhooks

log = logging.getLogger(__name__)


def evaluate_scan(started_at=None):
    """Checks every rule against the snapshot, just updated by a full
    scan, or by a check of the rules' own items begun at started_at."""
    with state.network_lock:
        items = state.network["items"]
        started_at = started_at or state.network["scan_started_at"]
    sizes = current_sizes(items)
    names = variant_names(items)
    _check_alerts(sizes, names)
    _restock(sizes, names, started_at or time.time())


def watch_list():
    """What network_browser.lua checks between full scans: every item
    with an alert or an enabled target or being measured, as {items: [{name: "mod:internal",
    damage}], fluids: [name], essentia: [aspect tag]}.
    getItemsInNetworkById() takes the name; the damage picks out this
    item from the others sharing that id."""
    items, fluids, essentia = set(), set(), set()
    rules = [t for t in store.stock.targets() if t["enabled"]] + store.stock.all_alerts()
    for rule in rules:
        if rule["kind"] == "fluid":
            fluids.add(rule["internal"])
        elif rule["kind"] == "essentia":
            essentia.add(rule["internal"])
        elif rule["mod"]:
            items.add((f"{rule['mod']}:{rule['internal']}", rule["damage"]))
    # Items being measured (gcm/production.py) are read as often.
    for key in production.meter_keys():
        mod, internal, damage, kind, _ = production.identity(key)
        if kind == "fluid":
            fluids.add(internal)
        elif kind == "essentia":
            essentia.add(internal)
        elif mod:
            items.add((f"{mod}:{internal}", damage))
    return {
        "items": [{"name": name, "damage": damage} for name, damage in sorted(items, key=str)],
        "fluids": sorted(fluids),
        "essentia": sorted(essentia),
    }


def current_sizes(items):
    return {store.items.key_of(it): it.get("size") or 0 for it in items}


def variant_names(items):
    """Each NBT variant's variant_name (a GregTech tool's material) by
    item key. Rules keep only the variant id; the name is what finds a
    tool's own icon."""
    return {store.items.key_of(it): it["variant_name"] for it in items if it.get("variant_name")}


def rule_icon(rule, names):
    return icons.resolve_icon(
        rule["mod"], rule["internal"], rule["damage"], rule["label"], rule["variant"], rule["kind"],
        names.get(rule["key"]),
    )


def _amount_text(n, kind):
    return charts.format_qty(n) + (" mB" if kind == "fluid" else "")


def _check_alerts(sizes, names):
    changes = []
    posted = set()
    for alert in store.stock.all_alerts():
        current = sizes.get(alert["key"], 0)  # gone from the network: none left
        low = current < alert["below"]
        if low and alert["armed"]:
            changes.append((alert["user_id"], alert["key"], False))
            text = (
                f"{alert['label']} is at {_amount_text(current, alert['kind'])} "
                f"(below {_amount_text(alert['below'], alert['kind'])})."
            )
            icon = rule_icon(alert, names)
            push.notify_users([alert["user_id"]], push.stock_message(alert["key"], alert["label"], icon, text))
            # Several users' alerts on one item fire together: one post.
            if alert["key"] not in posted:
                posted.add(alert["key"])
                webhooks.stock_low(text, icon, alert)
        elif not low and not alert["armed"]:
            changes.append((alert["user_id"], alert["key"], True))
    if changes:
        store.stock.set_armed(changes)


def _identity(target):
    return {"mod": target["mod"], "internal": target["internal"], "damage": target["damage"]}


def item_from(payload):
    """The item a rule is about, from a request body, or an error
    message: (item, None) or (None, message)."""
    item = {
        "label": payload.get("label"),
        "mod": payload.get("mod") or None,
        "internal": payload.get("internal"),
        "damage": payload.get("damage"),
        "kind": payload.get("kind") or "item",
        "variant": payload.get("variant") or None,
    }
    if not item["label"] or not item["internal"]:
        return None, "missing label/internal"
    if item["kind"] not in ("item", "fluid", "essentia"):
        return None, "kind must be item, fluid or essentia"
    if item["damage"] is not None and (isinstance(item["damage"], bool) or not isinstance(item["damage"], int)):
        return None, "damage must be a whole number"
    if item["variant"] is not None and not isinstance(item["variant"], str):
        return None, "variant must be a string"
    return item, None


def rule_key(item):
    return store.items.item_key(item["mod"], item["internal"], item["damage"], item["kind"], item["variant"])


def _positive(value):
    # Finite too: JSON's 1e400 reads as infinity, which a refill would
    # then ask the game for.
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def _network_item(key):
    with state.network_lock:
        return next((it for it in state.network["items"] if store.items.key_of(it) == key), None)


def set_alert(user_id, item, below):
    """Saves the user's low-stock alert on an item (from item_from()).
    Returns an error message, or None once saved."""
    if not _positive(below):
        return "below must be a positive number"
    store.stock.set_alert(user_id, item, below)
    return None


def set_target(user_id, item, keep_at_least, refill_to, enabled=True):
    """Saves the base's keep-in-stock target for an item (from
    item_from()), set by user_id. Returns an error message, or None once
    saved. Only for operators: it queues real crafts."""
    if not _positive(keep_at_least) or not _positive(refill_to):
        return "keep_at_least and refill_to must be positive numbers"
    if refill_to <= keep_at_least:
        return "refill_to must be more than keep_at_least"
    if not isinstance(enabled, bool):
        return "enabled must be true or false"
    # The game can only make what it has a pattern for, and the last
    # scan is the only place that says.
    network_item = _network_item(rule_key(item))
    if not (network_item and network_item.get("isCraftable")):
        return "only items the network can craft can be kept in stock"
    store.stock.set_target(user_id, item, keep_at_least, refill_to, enabled)
    return None


def rules(user):
    """Every keep-in-stock target, and the user's own alerts (none for
    None), each with the item's amount in the latest scan (null before
    any): {targets, alerts}."""
    with state.network_lock:
        items = state.network["items"]
        scanned = state.network["updated_at"] is not None or bool(items)
    sizes = current_sizes(items)
    names = variant_names(items)
    with state.crafts_lock:
        jobs = list(state.crafts["jobs"])
    pending = pending_auto_requests()
    stuck = tracking.waiting_cpus()

    def with_item(rule):
        current = sizes.get(rule["key"], 0) if scanned else None
        return {
            "key": rule["key"],
            "label": rule["label"],
            "mod": rule["mod"],
            "internal": rule["internal"],
            "damage": rule["damage"],
            "kind": rule["kind"],
            "variant": rule["variant"],
            "icon": rule_icon(rule, names),
            "current": current,
        }

    targets = []
    for t in store.stock.targets():
        row = with_item(t)
        low = row["current"] is not None and row["current"] < t["keep_at_least"]
        # Only while low: a CPU making the item for some other reason
        # isn't this target's doing.
        cpu = busy_cpu_making(t, jobs, stuck) if low else None
        if t["key"] in pending:
            status = "requested"
        elif cpu:
            status = "crafting"
        elif not t["enabled"]:
            status = "off"
        elif low and t["last_status"] in ("failed", "waiting"):
            status = t["last_status"]
        else:
            status = "low" if low else "ok"
        targets.append({
            **row,
            "keep_at_least": t["keep_at_least"],
            "refill_to": t["refill_to"],
            "enabled": t["enabled"],
            "status": status,
            "reason": t["last_reason"] if status in ("failed", "waiting") else None,
            "cpu": cpu,
            "last_requested_at": t["last_requested_at"],
            "last_status": t["last_status"],
            "last_reason": t["last_reason"],
        })

    alerts = []
    if user:
        for a in store.stock.alerts_for_user(user["id"]):
            row = with_item(a)
            alerts.append({**row, "below": a["below"], "low": row["current"] is not None and row["current"] < a["below"]})
    return {"targets": targets, "alerts": alerts}


def busy_cpu_making(target, jobs, stuck):
    """The name of a busy CPU whose job makes the target's item, or None.
    One in `stuck` (tracking.waiting_cpus()) doesn't count: it could be
    days before it makes any."""
    for job in jobs:
        if job.get("name") in stuck:
            continue
        output = commands.output_identity(job)
        if job.get("busy") and output and commands.same_output(output, _identity(target)):
            return job.get("name")
    return None


def pending_auto_requests():
    """Auto requests still waiting on the game, by target item key."""
    return {
        r["target_key"]: r
        for r in commands.craft_requests.select(lambda r: r["status"] == "pending" and r.get("source") == "auto")
    }


def _cpu_budget(jobs, received_at, poll_seconds):
    """How many auto-crafts may start now: idle CPUs past the ones kept
    free, less every request (anyone's) the game hasn't started yet."""
    if received_at is None or time.time() - received_at > state.stale_after(config.STALE_AFTER_SECONDS, poll_seconds):
        return 0  # no fresh word on which CPUs are idle
    idle = sum(1 for job in jobs if not job.get("busy"))
    waiting = len(commands.craft_requests.select(lambda r: r["status"] == "pending"))
    return idle - config.AUTOCRAFT_KEEP_IDLE_CPUS - waiting


def _restock(sizes, names, scan_started_at):
    low = []
    for target in store.stock.targets():
        current = sizes.get(target["key"], 0)
        if target["enabled"] and current < target["keep_at_least"]:
            low.append((current / target["keep_at_least"], current, target))
    if not low:
        return
    low.sort(key=lambda entry: entry[0])

    with state.crafts_lock:
        jobs = list(state.crafts["jobs"])
        received_at = state.crafts["received_at"]
        poll_seconds = state.crafts["poll_seconds"]
    pending = pending_auto_requests()
    stuck = tracking.waiting_cpus()
    just_made = store.crafts.items_ended_since(scan_started_at)
    budget = _cpu_budget(jobs, received_at, poll_seconds)
    now = time.time()

    for _, current, target in low:
        key = target["key"]
        if key in pending or busy_cpu_making(target, jobs, stuck):
            continue
        if (target["mod"], target["internal"], target["damage"]) in just_made:
            continue
        if (
            target["last_status"] == "failed"
            and target["last_requested_at"] is not None
            and now - target["last_requested_at"] < config.AUTOCRAFT_RETRY_SECONDS
        ):
            continue
        if budget <= 0:
            store.stock.record_waiting(key, "waiting for a free crafting CPU")
            continue
        # A whole number, as every craft request is: a target's amounts
        # may have fractions (gcm/commands.py, MAX_CRAFT_AMOUNT).
        amount = min(commands.MAX_CRAFT_AMOUNT, math.ceil(target["refill_to"] - current))
        req_id = commands.queue_craft(
            target["updated_by"],
            target["label"],
            target["mod"],
            target["internal"],
            target["damage"],
            amount,
            target["kind"],
            target["variant"],
            names.get(key),
            source="auto",
            target_key=key,
        )
        store.stock.record_auto_request(key, req_id, now)
        budget -= 1
        log.info("Requested %s x%s to keep it in stock", target["label"], amount)


def auto_request_result(req, status, reason):
    """The game's answer to a target's auto request: noted on the target,
    and a failure pushed to whoever has an alert on that item."""
    key = store.stock.record_auto_result(req["id"], status, reason)
    if key is None or status != "failed":
        return
    push.notify_users(store.stock.alert_holders(key), {
        **push.stock_message(key, req.get("label"), req.get("icon"), ""),
        "title": "Auto-craft failed",
        "body": f"Couldn't restock {req.get('label')}: {reason}",
    })
    webhooks.autocraft_failed(req.get("label"), req.get("icon"), reason, req)
