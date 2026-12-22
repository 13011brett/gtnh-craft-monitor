"""Craft requests and cancellations submitted from the browser, queued
in memory for craft_monitor.lua to poll, with their audit rows in
craft_request_history / craft_cancel_history kept in step. Endpoints
are in routes/craft_requests.py.

In memory rather than SQLite, same reasoning as the network browser:
a request's lifetime is minutes at most, and nothing here needs to
survive a server restart (startup closes any history row a previous
process left open - see store.requests.close_orphaned())."""

import threading
import time

from gcm import icons, inventory, nbt, state, store


class CommandQueue:
    """In-memory queue of browser-submitted commands that craft_monitor.lua
    polls for. A request is "picked up" once the game has fetched it from
    /pending. One that's never picked up means the game isn't polling,
    and it's expired rather than left to run whenever the game comes
    back; a picked-up one gets result_timeout to report back. Expired
    and otherwise finished records are kept for `retention` seconds
    after finishing so the browser can still show the outcome.

    Each record is handed to the game at most once: running a craft or
    a cancel twice does real damage (double resources, or cancelling the
    next job on that CPU), while a lost /pending response only costs a
    request that times out.

    Ids keep counting up across restarts (see start_after()): the game
    reports results by id, and may still be holding an id from before a
    restart that must not match a new request.

    Every change to a record goes through a method here, so the whole
    lifecycle (pending -> picked up -> finished -> dropped after
    retention) lives in this class. Endpoints get copies, never the
    stored records."""

    def __init__(
        self,
        pickup_timeout,
        result_timeout,
        retention,
        unclaimed_reason,
        finished_status,
        finished_at_field,
        on_expire,
        expired_fields=None,
    ):
        self.pickup_timeout = pickup_timeout
        self.result_timeout = result_timeout
        self.retention = retention
        self.unclaimed_reason = unclaimed_reason
        self.finished_status = finished_status
        self.finished_at_field = finished_at_field
        self.on_expire = on_expire  # (req_id, reason), called outside the lock
        self.expired_fields = expired_fields or {}
        self.lock = threading.Lock()
        self.requests = {}
        self._next_id = 1

    def reset(self):
        with self.lock:
            self.requests.clear()
            self._next_id = 1

    def drop_pending(self):
        """Forgets every request, keeping the ids moving on: after a restore
        their history rows are gone."""
        with self.lock:
            self.requests.clear()

    def start_after(self, last_id):
        """Makes new ids start above last_id - the highest id any earlier
        process handed out."""
        with self.lock:
            self._next_id = max(self._next_id, last_id + 1)

    def add(self, record, persist):
        """Stores a new pending record, assigning and returning its id.

        persist(req_id) writes the record's history row first, outside
        the lock: if it raises, the record is never queued, so the game
        can't run a request the browser was told failed (and might
        submit again). The id it reserved is simply skipped."""
        with self.lock:
            req_id = self._next_id
            self._next_id += 1
        persist(req_id)
        with self.lock:
            self.requests[req_id] = {"id": req_id, **record, "status": "pending"}
        return req_id

    def _expire_locked(self):
        now = time.time()
        expired = []
        for req_id, req in list(self.requests.items()):
            if req["status"] == "pending":
                picked_up_at = req.get("picked_up_at")
                if picked_up_at is None:
                    if now - req["created_at"] <= self.pickup_timeout:
                        continue
                    reason = self.unclaimed_reason
                elif now - picked_up_at > self.result_timeout:
                    reason = "no result from the game - check in-game"
                else:
                    continue
                req.update(self.expired_fields)
                req["status"] = self.finished_status
                req["reason"] = reason
                req[self.finished_at_field] = now
                expired.append((req_id, reason))
            else:
                finished_at = req.get(self.finished_at_field, req["created_at"])
                if now - finished_at > self.retention:
                    del self.requests[req_id]
        return expired

    def _record_expired(self, expired):
        for req_id, reason in expired:
            self.on_expire(req_id, reason)

    def select(self, predicate):
        """Expires stale records, then returns copies of those matching
        predicate."""
        with self.lock:
            expired = self._expire_locked()
            selected = [dict(r) for r in self.requests.values() if predicate(r)]
        self._record_expired(expired)
        return selected

    def claim_pending(self):
        """For the game's /pending poll: expires stale records, marks every
        pending one not yet picked up as picked up, and returns copies of
        just those."""
        now = time.time()
        with self.lock:
            expired = self._expire_locked()
            pending = [
                r
                for r in self.requests.values()
                if r["status"] == "pending" and "picked_up_at" not in r
            ]
            for r in pending:
                r["picked_up_at"] = now
            pending = [dict(r) for r in pending]
        self._record_expired(expired)
        return pending

    def resolve(self, req_id, status, remove=False, **fields):
        """Records the game's result for a request: sets status, the
        finished-at field and `fields`, and with remove=True drops the
        record. Returns a copy of the record, or None for an unknown id.

        A record that already expired is still updated: the expiry only
        meant the game was slow to answer, and its answer is what really
        happened in-game."""
        with self.lock:
            req = self.requests.get(req_id)
            if req is None:
                return None
            req.update(fields)
            req["status"] = status
            req[self.finished_at_field] = time.time()
            if remove:
                del self.requests[req_id]
            return dict(req)

    def dismiss(self, req_id, user_id):
        """Drops a finished record the user owns, once they've seen its
        outcome. A pending one stays: the game may still report on it,
        and that result must land somewhere."""
        with self.lock:
            req = self.requests.get(req_id)
            if req and req["user_id"] == user_id and req["status"] != "pending":
                del self.requests[req_id]


# A picked-up craft request stays pending while AE2 plans the craft
# (minutes for a big job), so it gets a much longer result timeout than
# a cancellation.
craft_requests = CommandQueue(
    pickup_timeout=120,
    result_timeout=3600,
    retention=86400,
    unclaimed_reason="the game didn't pick up this request - is craft_monitor running?",
    finished_status="failed",
    finished_at_field="failed_at",
    on_expire=lambda req_id, reason: _expire_craft_request(req_id, reason),
)


def _expire_craft_request(req_id, reason):
    store.requests.resolve_request(req_id, "failed", reason, None, only_if_open=True)
    store.stock.record_auto_result(req_id, "failed", reason)


# The most one craft request may ask for: far above any real craft. The
# game reads the amount as a whole number (OC's AE2 driver takes a long,
# cutting off a fraction), so only whole numbers are taken, or the job
# would make a different amount from the one the page and history show.
MAX_CRAFT_AMOUNT = 10**12


def craft_amount_error(amount):
    """Why amount can't be a craft request's amount, or None. A float is
    fine if it's whole (5.0); infinity (JSON's 1e400) and NaN aren't,
    and would also have made the game's /pending poll invalid JSON."""
    if isinstance(amount, float) and amount.is_integer():
        amount = int(amount)
    if isinstance(amount, bool) or not isinstance(amount, int) or not 1 <= amount <= MAX_CRAFT_AMOUNT:
        return f"amount must be a whole number from 1 to {MAX_CRAFT_AMOUNT:,}"
    return None


def craft_request_error(label, internal, amount, kind, variant, mod=None):
    """Why a craft request can't be queued as given, or None."""
    if not isinstance(label, str) or not label or not isinstance(internal, str) or not internal:
        return "missing label/internal"
    if mod is not None and not isinstance(mod, str):
        return "mod must be a string"
    amount_error = craft_amount_error(amount)
    if amount_error:
        return amount_error
    if kind not in ("item", "fluid"):
        return "kind must be item or fluid"
    if variant is not None and not isinstance(variant, str):
        return "variant must be a string"
    return None


def request_options(payload):
    """The AE2 options a request from the page asks for, as the queue_*
    functions take them: ignore_missing starts the craft even if
    ingredients are missing, lite plans it with AE2's faster, simpler
    calculation. craft_monitor.lua makes a plain request where
    OpenComputers is too old for them (state.request_options)."""
    return {"ignore_missing": payload.get("ignore_missing") is True, "lite": payload.get("lite") is True}


def queue_craft(user_id, label, mod, internal, damage, amount, kind, variant=None,
                variant_name=None, source="manual", target_key=None, options=None):
    """Queues a craft request for craft_monitor.lua and writes its history
    row; returns its id. source is "manual" for one made on the page,
    "assistant" for one an AI assistant made through /mcp, or
    "auto" for a keep-in-stock target's (target_key: that target's item
    key). options: request_options()'s, None for neither."""
    created_at = time.time()
    return craft_requests.add(
        {
            "user_id": user_id,
            "label": label,
            "mod": mod,
            "internal": internal,
            "damage": damage,
            "amount": amount,
            "kind": kind,  # "item" or "fluid": getCraftable()'s stack type
            "icon": icons.resolve_icon(mod, internal, damage, label, variant, variant_name=variant_name),
            # An NBT variant (gcm/inventory.py): craft_monitor.lua asks
            # for the pattern whose output has exactly this NBT (tag, from
            # the last scan), and fails the request without one.
            "variant": variant,
            "variant_name": str(variant_name) if variant_name else None,
            "tag": inventory.variant_tag(mod, internal, damage, kind, variant),
            **(options or request_options({})),
            "source": source,
            "target_key": target_key,
            # status: pending -> accepted (removed from list, real pin
            # takes over) | failed (stays until dismissed)
            "reason": None,
            "cpu_name": None,
            "created_at": created_at,
        },
        lambda req_id: store.requests.record_request(
            req_id, user_id, label, mod, internal, damage, amount, kind, created_at, source
        ),
    )


# The most names a kit request offers the game (kit_names below).
KIT_NAMES_MAX = 64


def kit_label(name, n=1):
    """What a multiblock kit's job makes, as the game will name it: "<name>
    kit", or "<name> kit #n" for the nth name, used when a busy kit slot
    already has the plain one."""
    return f"{name} kit" if n == 1 else f"{name} kit #{n}"


def queue_kit(user_id, name, mod, internal, damage, inputs, source="manual", options=None):
    """Queues a multiblock kit as ONE craft request (queue_pattern_job):
    its output is the controller, named "<name> kit"."""
    return queue_pattern_job(user_id, name, mod, internal, damage, inputs, source, options)


def queue_pattern_job(user_id, name, mod, internal, damage, inputs, source="manual", options=None):
    """Queues several items as ONE craft request (a multiblock kit, a
    batch): craft_monitor.lua rewrites a kit pattern in the base's kit
    interface so its inputs are `inputs` ([{mod, internal, damage,
    amount, kind?}]) and its output the item mod:internal:damage, named
    "<name> kit", then requests that. AE2 plans it as one job, sharing
    what the inputs have in common, and the interface pushes them back
    into the network (docs/in-game.md has the setup). Returns its id.

    Two kit patterns that make the same name are two patterns for one
    output, and AE2 may plan either, so the request offers kit_names:
    the plain name, then numbered ones, one per kit slot. The script
    takes the first one no busy slot has and reports it with the result
    (routes/craft_requests.py). label and tag are the plain name's."""
    label = kit_label(name)
    names = [
        {"label": kit_label(name, n), "tag": nbt.display_name_hex(kit_label(name, n))}
        for n in range(1, min(max(1, state.kit_slots()), KIT_NAMES_MAX) + 1)
    ]
    created_at = time.time()
    return craft_requests.add(
        {
            "user_id": user_id,
            "label": label,
            "mod": mod,
            "internal": internal,
            "damage": damage,
            "amount": 1,
            "kind": "item",
            "icon": icons.resolve_icon(mod, internal, damage, name),
            "variant": None,
            "variant_name": None,
            # The name, as NBT: getCraftable() then finds the kit pattern's
            # output and not the item's own pattern.
            "tag": names[0]["tag"],
            "kit_names": names,
            "kit_inputs": [_kit_input(i) for i in inputs],
            **(options or request_options({})),
            "source": source,
            "target_key": None,
            "reason": None,
            "cpu_name": None,
            "created_at": created_at,
        },
        lambda req_id: store.requests.record_request(
            req_id, user_id, label, mod, internal, damage, 1, "item", created_at, source
        ),
    )


def _kit_input(i):
    """One of a kit pattern's inputs as craft_monitor.lua writes it. A
    fluid's carries its type: only a script that reported kit_fluids
    is sent one (gcm/batches.py)."""
    if i.get("kind") == "fluid":
        return {"name": i["internal"], "damage": 0, "size": int(i["amount"]), "type": "fluid"}
    return {"name": f"{i['mod']}:{i['internal']}", "damage": int(i["damage"] or 0), "size": int(i["amount"])}


# Craft cancellation. Simpler than craft REQUESTS: AE2's cancel() call
# (confirmed from source) resolves synchronously on Lua's side - call
# it, get true/false back immediately, no multi-poll-cycle isComputing/
# CraftingStatus tracking needed the way .request() requires. So this is
# one round trip per cancellation, not a whole pending-state lifecycle -
# a lighter-weight mirror of the craft-request pattern, not a full copy
# of it.
# id -> {id, user_id, cpu_name, expected_output, status, success,
# reason, created_at}
#
# The browser stops waiting after ~15s and tells the user the game
# didn't respond, so an unclaimed cancel must not run later (it could
# hit a different job on that CPU by then).
cancel_requests = CommandQueue(
    pickup_timeout=20,
    result_timeout=300,
    retention=600,
    unclaimed_reason="the game didn't pick up this cancellation",
    finished_status="resolved",
    finished_at_field="resolved_at",
    expired_fields={"success": False},
    on_expire=lambda req_id, reason: store.requests.resolve_cancel(
        req_id, False, reason, only_if_open=True
    ),
)


def output_identity(job):
    """{mod, internal, damage} of what the job on this CPU is making, the
    form craft_monitor.lua compares against the CPU's finalOutput() - or
    None when that isn't reported."""
    if not job.get("final_output_internal"):
        return None
    return {
        "mod": job.get("final_output_mod"),
        "internal": job.get("final_output_internal"),
        "damage": job.get("final_output_damage"),
    }


def same_output(a, b):
    """Whether two output identities name the same item."""
    return all(a.get(key) == b.get(key) for key in ("mod", "internal", "damage"))


# Why a cancel isn't sent: the job it was for has ended.
OTHER_JOB_REASON = "a different job is now running on this CPU - not cancelled"


def _same_start(a, b):
    return abs(a - b) < 1e-6


def request_cancel(user_id, cpu_name, shown_output=None, source="manual", shown_started_at=None):
    """Queues cancelling the job on a busy CPU. Returns (id, None), or
    (None, (error message, HTTP status)) when it can't be cancelled.
    shown_output is what the user saw the job making (output_identity's
    form), and shown_started_at that job's started_at as /api/crafts gave
    it, if known: when the CPU has moved on to another job since, the one
    they meant to cancel is gone, and nothing is queued. The start tells
    apart two jobs making the same item one after the other (a Level
    Maintainer's), and jobs on a CPU with no Crafting Monitor."""
    if not cpu_name:
        return None, ("missing cpu_name", 400)

    # Can only cancel a CPU that's actually busy right now - same
    # reasoning as craft-request's own "only a busy CPU can be pinned"
    # check, and it doesn't make sense to queue a cancel for something
    # with nothing running on it.
    with state.crafts_lock:
        jobs = state.crafts.get("jobs", [])
    job = next((j for j in jobs if j.get("name") == cpu_name), None)
    if job is None:
        return None, ("unknown cpu_name", 404)
    if not job.get("busy"):
        return None, ("CPU is not currently busy - nothing to cancel", 400)

    # A CPU runs one job after another, so the cancel names the job too:
    # what it's making, as the user saw it and as the latest status
    # report has it. If those already differ, the job the user meant to
    # cancel is gone. Lua checks it once more against the CPU itself
    # right before cancelling. None when the CPU has no Crafting Monitor
    # to report its output - then only the CPU name is known.
    expected_output = output_identity(job)
    if isinstance(shown_output, dict) and expected_output and not same_output(expected_output, shown_output):
        return None, (OTHER_JOB_REASON, 409)
    started_at = job.get("started_at")
    if (isinstance(shown_started_at, (int, float)) and not isinstance(shown_started_at, bool)
            and started_at is not None and not _same_start(started_at, shown_started_at)):
        return None, (OTHER_JOB_REASON, 409)

    created_at = time.time()
    req_id = cancel_requests.add(
        {
            "user_id": user_id,
            "cpu_name": cpu_name,
            "expected_output": expected_output,
            # The job's start, checked again as the game picks the cancel
            # up (claim_cancels()); None when the server hadn't seen it.
            "started_at": started_at,
            # status: pending -> resolved
            "success": None,
            "reason": None,
            "created_at": created_at,
        },
        lambda req_id: store.requests.record_cancel(
            req_id, user_id, cpu_name, created_at, job.get("final_output"), job.get("final_output_icon"), source
        ),
    )
    return req_id, None


def claim_cancels():
    """For the game's /cancel/pending poll: (the cancels to carry out,
    the ids of those whose CPU has started another job since they were
    asked for, as far as the latest status report says). Those would
    cancel the wrong job; the caller answers them with OTHER_JOB_REASON
    instead of sending them."""
    claimed = cancel_requests.claim_pending()
    with state.crafts_lock:
        jobs = {j.get("name"): j for j in state.crafts.get("jobs", [])}
    send, refused = [], []
    for req in claimed:
        job = jobs.get(req["cpu_name"])
        current = job.get("started_at") if job and job.get("busy") else None
        if req.get("started_at") is not None and current is not None and not _same_start(current, req["started_at"]):
            refused.append(req["id"])
        else:
            send.append(req)
    return send, refused


def reset():
    craft_requests.reset()
    cancel_requests.reset()
