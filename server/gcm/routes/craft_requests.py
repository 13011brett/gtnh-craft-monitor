"""Craft requests and cancellations submitted from the browser and
carried out by craft_monitor.lua, via the queues in gcm/commands.py.

Two-sided auth:
  - Lua-facing endpoints (poll pending, report results) use the same
    API_KEY every other Lua<->server call already uses.
  - Browser-facing endpoints use the signed-in user's session;
    submitting or cancelling a craft additionally requires the
    operator or admin role."""


from flask import Blueprint, g, jsonify

from gcm import auth, batches, commands, inventory, mctext, multiblocks, patterns, request_body, state, stock, store, tracking


bp = Blueprint("craft_requests", __name__)

# The most requests one batch may queue: a multiblock kit has at most a
# few dozen blocks.
MAX_BATCH = 100


@bp.route("/api/craft/request", methods=["POST"])
@auth.login_required
@auth.operator_required
def craft_request_post():
    user_id = g.user["id"]

    payload = request_body.json_object()
    label = payload.get("label")
    mod = payload.get("mod")
    internal = payload.get("internal")
    damage = payload.get("damage")
    amount = payload.get("amount")
    kind = payload.get("kind") or "item"
    variant = payload.get("variant") or None
    variant_name = payload.get("variant_name") or None

    error = commands.craft_request_error(label, internal, amount, kind, variant, mod)
    if error:
        return jsonify({"error": error}), 400

    req_id = commands.queue_craft(
        user_id, label, mod, internal, damage, int(amount), kind, variant, variant_name,
        options=commands.request_options(payload),
    )
    return jsonify({"ok": True, "id": req_id})


@bp.route("/api/craft/request-batch", methods=["POST"])
@auth.login_required
@auth.operator_required
def craft_request_batch_post():
    """Several craft requests at once (a multiblock kit's): {requests:
    [{label, mod, internal, damage, amount}], ignore_missing, lite}, all
    items. Each is queued as its own request, as if made one by one; none
    is if any is wrong."""
    payload = request_body.json_object()
    rows = payload.get("requests")
    if not isinstance(rows, list) or not rows:
        return jsonify({"error": "requests must be a non-empty list"}), 400
    if len(rows) > MAX_BATCH:
        return jsonify({"error": f"at most {MAX_BATCH} requests at once"}), 400
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            return jsonify({"error": f"request {i + 1} isn't an object"}), 400
        error = commands.craft_request_error(row.get("label"), row.get("internal"), row.get("amount"), "item", None,
                                             row.get("mod"))
        if error:
            return jsonify({"error": f"{row.get('label') or f'request {i + 1}'}: {error}"}), 400
    ids = [
        commands.queue_craft(g.user["id"], row["label"], row.get("mod"), row["internal"], row.get("damage"),
                             int(row["amount"]), "item", options=commands.request_options(payload))
        for row in rows
    ]
    return jsonify({"ok": True, "ids": ids})


@bp.route("/api/craft/request-kit", methods=["POST"])
@auth.login_required
@auth.operator_required
def craft_request_kit_post():
    """A multiblock kit as one craft job (commands.queue_kit): {key,
    count, tiers: {channel: tier}, amounts: {row key: how many to
    craft}, ignore_missing, lite}, the kit's rows as
    /api/multiblocks/kit gives them.

    AE2 takes a pattern's inputs from storage first and crafts only the
    rest, so each input is what's in stock of the block plus how many to
    craft. All of the stock, not just what the kit needs: otherwise a
    block with more in stock than the kit needs would be taken from
    storage instead of crafted. The blocks come straight back into the
    network when the job ends."""
    payload = request_body.json_object()
    key = payload.get("key")
    tiers = payload.get("tiers") or {}
    amounts = payload.get("amounts")
    if not isinstance(key, str) or not isinstance(tiers, dict) or not isinstance(amounts, dict):
        return jsonify({"error": "key, tiers and amounts are needed"}), 400
    slots = state.kit_slots()
    if not slots:
        return jsonify({"error": "The game has no kit interface to request kits through - "
                                 "request each block on its own instead"}), 409
    try:
        count = int(payload.get("count") or 1)
    except (TypeError, ValueError):
        return jsonify({"error": "count must be a number"}), 400
    result = multiblocks.kit(key, tiers, count) if key.count(":") >= 2 else None
    if result is None:
        return jsonify({"error": "no kit for that item"}), 404
    inputs = []
    for row in result["rows"]:
        n = amounts.get(row["key"], 0)
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            return jsonify({"error": f"{row['name']}: amount must be a whole number"}), 400
        if n == 0:
            continue
        if not row["craftable"]:
            return jsonify({"error": f"{row['name']}: the network has no pattern for it"}), 400
        inputs.append({**row, "amount": row["have"] + n})
    if not inputs:
        return jsonify({"error": "nothing to request"}), 400
    controller = result["controller"]
    mod, internal, damage = controller["key"].rsplit(":", 2)
    # The damage as a number: OC reads a stack's damage only as one.
    req_id = commands.queue_kit(g.user["id"], mctext.plain(controller["name"]), mod, internal, int(damage), inputs,
                                options=commands.request_options(payload))
    return jsonify({"ok": True, "id": req_id})


def _batch_answer(user_id):
    """The account's batch as the page shows it (gcm/batches.py)."""
    plan_available = patterns.missing() is None
    return {
        "items": batches.describe(store.batches.get(user_id)),
        **batches.capabilities(),
        "plan_available": plan_available,
        "plan_unavailable_reason": None if plan_available else patterns.missing_reason("crafting plan"),
        "needs_terminal": patterns.terminal_missing(),
    }


@bp.route("/api/batch", methods=["GET"])
@auth.login_required
@auth.operator_required
def batch_get():
    return jsonify(_batch_answer(g.user["id"]))


@bp.route("/api/batch", methods=["PUT"])
@auth.login_required
@auth.operator_required
def batch_put():
    """Replaces the batch: {items: [{key, amount, name?, from?}]}."""
    rows, error = batches.parse(request_body.json_object().get("items"))
    if error:
        return jsonify({"error": error}), 400
    store.batches.save(g.user["id"], rows)
    return jsonify(_batch_answer(g.user["id"]))


@bp.route("/api/batch/add", methods=["POST"])
@auth.login_required
@auth.operator_required
def batch_add_post():
    """Adds to the batch: {items: [...]} as PUT takes them; an item
    already in it has the amounts added up."""
    added, error = batches.parse(request_body.json_object().get("items"))
    if not error and not added:
        error = "nothing to add"
    if not error:
        rows, error = batches.merge(store.batches.get(g.user["id"]), added)
    if error:
        return jsonify({"error": error}), 400
    store.batches.save(g.user["id"], rows)
    return jsonify(_batch_answer(g.user["id"]))


@bp.route("/api/craft/request-batch-job", methods=["POST"])
@auth.login_required
@auth.operator_required
def craft_request_batch_job_post():
    """Requests a batch (gcm/batches.py): {items: [{key, amount}],
    separate: bool, ignore_missing, lite}, the rows the player reviewed -
    as one job, or each as its own craft with separate. The account's
    batch is emptied once they're queued."""
    payload = request_body.json_object()
    separate = payload.get("separate") is True
    rows, error = batches.parse(payload.get("items"))
    if error:
        return jsonify({"error": error}), 400
    rows = batches.describe(rows)
    error = batches.check(rows, one_job=not separate)
    if error:
        status = 409 if not separate and not state.kit_slots() else 400
        return jsonify({"error": error}), status
    user_id = g.user["id"]
    options = commands.request_options(payload)
    if separate:
        ids = batches.queue_separately(user_id, rows, options=options)
        answer = {"ok": True, "ids": ids}
    else:
        req_id, label = batches.queue_job(user_id, rows, options=options)
        answer = {"ok": True, "id": req_id, "label": label}
    store.batches.save(user_id, [])
    return jsonify(answer)


@bp.route("/api/craft/requests", methods=["GET"])
@auth.login_required
def craft_requests_get():
    user_id = g.user["id"]
    # "accepted" requests aren't returned here at all - the moment one
    # is accepted, a real pin is created and it's the pin (existing
    # infrastructure) that represents it from then on, not this
    # ephemeral request record.
    # A keep-in-stock target's requests are shown with the target
    # instead (routes/stock.py), not as this user's own.
    mine = commands.craft_requests.select(
        lambda r: r["user_id"] == user_id
        and r["status"] in ("pending", "failed")
        and r.get("source") != "auto"
    )
    mine.sort(key=lambda r: r["created_at"], reverse=True)
    for r in mine:
        r.pop("tag", None)  # only for the game
        r.pop("kit_inputs", None)
        r.pop("kit_names", None)
    return jsonify({"requests": mine})


@bp.route("/api/craft/requests/<int:req_id>/dismiss", methods=["POST"])
@auth.login_required
def craft_request_dismiss(req_id):
    commands.craft_requests.dismiss(req_id, g.user["id"])
    return jsonify({"ok": True})


@bp.route("/api/craft/requests/pending", methods=["GET"])
@auth.api_key_required
def craft_requests_pending():
    # Lua polling for work - every user's pending requests at once.
    answer = {"requests": commands.craft_requests.claim_pending()}
    # Until the script has said whether its requests can ignore missing
    # ingredients: something craftable for it to find that out from.
    if state.request_options() is None:
        probe = inventory.some_craftable()
        if probe:
            answer["options_probe"] = probe
    return jsonify(answer)


def kit_label_used(req_id, label):
    """The kit name the game says it used for a kit request, if it's one
    of the names the request offered (commands.queue_kit); else None."""
    if not isinstance(label, str):
        return None
    found = commands.craft_requests.select(lambda r: r["id"] == req_id)
    names = found[0].get("kit_names") if found else None
    return label if names and any(n["label"] == label for n in names) else None


@bp.route("/api/craft/requests/<int:req_id>/result", methods=["POST"])
@auth.api_key_required
def craft_request_result(req_id):
    payload = request_body.json_object()
    status = payload.get("status")
    if status not in ("accepted", "failed"):
        return jsonify({"error": "status must be accepted or failed"}), 400

    cpu_name = payload.get("cpu_name")
    reason = None if status == "accepted" else payload.get("reason") or "request failed"
    label = kit_label_used(req_id, payload.get("label"))

    # The audit row first: if writing it fails, the request stays pending
    # in memory and its expiry still gets to close the row.
    store.requests.resolve_request(req_id, status, reason, cpu_name, label=label)

    named = {"label": label} if label else {}
    if status == "accepted":
        # Accepted requests leave the queue: the CPU pin takes over.
        req = commands.craft_requests.resolve(req_id, status, remove=True, cpu_name=cpu_name, **named)
    else:
        req = commands.craft_requests.resolve(req_id, status, reason=reason, **named)
    if req is None:
        return jsonify({"error": "unknown request id"}), 404

    auto = req.get("source") == "auto"
    if auto:
        stock.auto_request_result(req, status, reason)
    if status == "accepted" and cpu_name:
        tracking.start_requested_job(
            req["user_id"], cpu_name, req.get("label"), req.get("icon"), req["created_at"],
            request_id=req_id if payload.get("watching") is True else None,
            auto=auto,
            ignore_missing=req.get("ignore_missing") is True,
        )

    return jsonify({"ok": True})


@bp.route("/api/craft/requests/<int:req_id>/outcome", methods=["POST"])
@auth.api_key_required
def craft_request_outcome(req_id):
    # How an accepted request's job ended, from its own AE2 crafting link
    # - sent only for requests accepted with watching=true.
    payload = request_body.json_object()
    outcome = payload.get("outcome")
    cpu_name = payload.get("cpu_name")
    if outcome not in ("finished", "cancelled"):
        return jsonify({"error": "outcome must be finished or cancelled"}), 400
    if not isinstance(cpu_name, str) or not cpu_name:
        return jsonify({"error": "missing cpu_name"}), 400
    # Not an error when the job is no longer tracked: it was already
    # judged without this, and there's nothing for the game to retry.
    return jsonify({"ok": True, "applied": tracking.report_outcome(req_id, cpu_name, outcome)})


@bp.route("/api/craft/cancel", methods=["POST"])
@auth.login_required
@auth.operator_required
def craft_cancel_post():
    user_id = g.user["id"]

    payload = request_body.json_object()
    req_id, error = commands.request_cancel(user_id, payload.get("cpu_name"), payload.get("expected_output"),
                                            shown_started_at=payload.get("expected_started_at"))
    if error:
        message, status = error
        return jsonify({"error": message}), status
    return jsonify({"ok": True, "id": req_id})


@bp.route("/api/craft/cancel/<int:req_id>", methods=["GET"])
@auth.login_required
def craft_cancel_get(req_id):
    user_id = g.user["id"]
    found = commands.cancel_requests.select(
        lambda r: r["id"] == req_id and r["user_id"] == user_id
    )
    if not found:
        return jsonify({"error": "unknown request id"}), 404
    return jsonify(found[0])


@bp.route("/api/craft/cancel/pending", methods=["GET"])
@auth.api_key_required
def craft_cancel_pending():
    send, refused = commands.claim_cancels()
    for req_id in refused:
        store.requests.resolve_cancel(req_id, False, commands.OTHER_JOB_REASON)
        commands.cancel_requests.resolve(req_id, "resolved", success=False, reason=commands.OTHER_JOB_REASON)
    return jsonify({"requests": send})


@bp.route("/api/craft/cancel/<int:req_id>/result", methods=["POST"])
@auth.api_key_required
def craft_cancel_result(req_id):
    payload = request_body.json_object()
    success = bool(payload.get("success"))
    reason = payload.get("reason")

    store.requests.resolve_cancel(req_id, success, reason)

    req = commands.cancel_requests.resolve(req_id, "resolved", success=success, reason=reason)
    if req is None:
        return jsonify({"error": "unknown request id"}), 404

    return jsonify({"ok": True})
