"""Crafting-CPU status from craft_monitor.lua, per-user CPU pins and
completion notifications, and the Lua debug-dump channel."""

import secrets
import time
from collections import Counter

from flask import Blueprint, g, jsonify, request, Response

from gcm import (
    auth, bottlenecks, config, craft_stats, gamedata_check, icons, job_links, job_tree, patterns, planner,
    request_body, state, store, tracking,
)


bp = Blueprint("crafts", __name__)


# user_completions rows older than this get pruned.
COMPLETIONS_MAX_AGE_SECONDS = 30 * 86400


_DEBUG_DUMPS_KEEP = 10


@bp.route("/api/debug", methods=["POST"])
@auth.api_key_required
def debug_post():
    payload = request_body.json_object()
    with state.crafts_lock:
        state.debug_dumps.append(
            {
                "tag": payload.get("tag", "?"),
                "dump": payload.get("dump", ""),
                "received_at": time.time(),
            }
        )
        del state.debug_dumps[:-_DEBUG_DUMPS_KEEP]
    return jsonify({"ok": True})


@bp.route("/api/debug", methods=["GET"])
@auth.operator_required
def debug_get():
    with state.crafts_lock:
        if not state.debug_dumps:
            return Response("(no debug dumps received yet)", mimetype="text/plain")
        parts = []
        for d in state.debug_dumps:
            when = time.strftime("%H:%M:%S", time.localtime(d["received_at"]))
            parts.append(f"===== [{when}] {d['tag']} =====\n{d['dump']}")
        return Response("\n\n".join(parts), mimetype="text/plain")


def _cpu_size(v):
    """A CPU's storage or coprocessors: a number within +-2^53, or 0, as
    craft_monitor.lua's cpu_size() reads them. Compared, not converted, so
    neither a NaN nor an integer too big for a float gets through."""
    if isinstance(v, (int, float)) and not isinstance(v, bool) and -(2**53) < v < 2**53:
        return v
    return 0


def _size_label(storage):
    """A storage size as a CPU's name shows it, as craft_monitor.lua's
    size_label(): whole KB, or MB/GB when it's an exact number of them."""
    n, unit = int(_cpu_size(storage) // 1024), 0
    while unit < 2 and n >= 1024 and n % 1024 == 0:
        n, unit = n // 1024, unit + 1
    return f"{n}{'kMG'[unit]}"


def name_cpus(jobs):
    """Gives each CPU without a name of its own - none (AE2 reports an
    empty one) or one another CPU shares - a made-up one, its storage
    after the shared name if any, numbered within that name and size:
    "68k #1", "Main 64k #2". Marked `auto_named`, so the page can say so.
    As craft_monitor.lua's get_cpus() does, so keep them alike (its
    comment says why it's done this way). Without, several CPUs were the
    same one: tracking skipped the nameless and merged the rest, and the
    page couldn't open one's ingredients. Older scripts still send such
    names - and key each job's last look (last_busy) by the name, so CPUs
    sharing one carry the same one, the last busy one's. It's dropped
    from a job named here: tracking then judges that job's end from the
    reports alone, as it did before last_busy, rather than from another
    CPU's lists. jobs is a list of dicts (crafts_post checks)."""
    def own_name(job):
        name = job.get("name")
        return name if isinstance(name, str) and name else None

    count = Counter(own_name(job) for job in jobs)
    taken, groups = set(), {}
    for i, job in enumerate(jobs):
        name = own_name(job)
        if name is not None and count[name] == 1:
            taken.add(name)
            # Only the script's own flag, on a name it made up.
            if job.get("auto_named") is not True:
                job.pop("auto_named", None)
            continue
        label = _size_label(job.get("storage"))
        groups.setdefault(f"{name} {label}" if name else label, []).append((i, job))
    for base, group in groups.items():
        group.sort(key=lambda g: (-_cpu_size(g[1].get("storage")), -_cpu_size(g[1].get("coprocessors")), g[0]))
        n = 0
        for _, job in group:
            n += 1
            while f"{base} #{n}" in taken:
                n += 1
            job["name"], job["auto_named"] = f"{base} #{n}", True
            job.pop("last_busy", None)
    return jobs


@bp.route("/api/crafts", methods=["POST"])
@auth.api_key_required
def crafts_post():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "invalid payload"}), 400

    jobs = payload.get("jobs") or []
    if not isinstance(jobs, list) or not all(isinstance(j, dict) for j in jobs):
        return jsonify({"error": "invalid jobs"}), 400
    jobs = icons.attach_job_icons(name_cpus(jobs))

    # Before storing: it also fills in each job's progress. Outside
    # crafts_lock - tracking has its own lock.
    tracking.process_jobs(jobs)
    gamedata_check.note_jobs(jobs)

    with state.crafts_lock:
        first = state.crafts["received_at"] is None
        state.crafts["jobs"] = jobs
        state.crafts["source"] = payload.get("source")
        state.crafts["received_at"] = time.time()
        state.crafts["poll_seconds"] = state.reported_interval(payload.get("poll_seconds"))
        slots = payload.get("kit_slots")
        state.crafts["kit_slots"] = slots if isinstance(slots, int) and not isinstance(slots, bool) and slots >= 0 else None
        state.crafts["kit_fluids"] = payload.get("kit_fluids") is True
        options = payload.get("request_options")
        state.crafts["request_options"] = options if isinstance(options, bool) else None
    # Once per process: remembers there's a craft_monitor.lua to wait
    # for after a restart, so the page says it's late rather than
    # telling the admin to connect one.
    if first:
        store.settings.save({"crafts_reported": True})

    return jsonify({"ok": True})


# A new process starts with no report, which a received_at of None
# can't tell apart from the last process's.
_PROCESS_TAG = secrets.token_hex(4)


@bp.route("/api/crafts", methods=["GET"])
@auth.viewer_required
def crafts_get():
    # Every open tab polls this each second, but the jobs only change
    # when craft_monitor.lua posts - so an ETag turns most polls into an
    # empty 304. age_seconds and stale are as of the response that
    # carried the body: the page counts the age on from there, and
    # judges staleness itself against stale_after_seconds, since a 304
    # can't tell it the game has gone quiet.
    with state.crafts_lock:
        received_at = state.crafts["received_at"]
        etag = f"{_PROCESS_TAG}-{received_at}"
        if request.if_none_match.contains(etag):
            response = Response(status=304)
        else:
            age = (time.time() - received_at) if received_at else None
            stale_after = state.stale_after(config.STALE_AFTER_SECONDS, state.crafts["poll_seconds"])
            response = jsonify(
                {
                    "jobs": state.crafts["jobs"],
                    "source": state.crafts["source"],
                    "ever_reported": received_at is not None
                    or store.settings.load().get("crafts_reported") is True,
                    "age_seconds": age,
                    "stale": age is None or age > stale_after,
                    "stale_after_seconds": stale_after,
                    "request_options": state.crafts["request_options"],
                }
            )
    response.set_etag(etag)
    response.headers["Cache-Control"] = "no-cache"
    return response


@bp.route("/api/crafts/<cpu>/tree", methods=["GET"])
@auth.viewer_required
def crafts_tree_get(cpu):
    """A busy CPU's job as a tree (gcm/job_tree.py), the first levels of
    it; ?path=0.3.1&version=... sends one step's steps, as the craft
    plan's tree does, and ?reveal=<item key>...&version=... the way to
    each place those items are at (planner.reveal), for the filter box.
    {tree: null, reason} when there's none to show, {stale: true} when
    the job or patterns changed since `version`."""
    path_raw = request.args.get("path")
    path = None
    if path_raw is not None:
        try:
            path = [int(p) for p in path_raw.split(".")] if path_raw else []
        except ValueError:
            return jsonify({"error": "bad path"}), 400
    reveal = request.args.getlist("reveal")
    version = job_tree.version(cpu)
    if (path is not None or reveal) and (version is None or request.args.get("version") != version):
        return jsonify({"stale": True})
    result, reason = job_tree.tree(cpu)
    if result is None:
        return jsonify({"tree": None, "reason": reason, "needs_terminal": patterns.terminal_missing()})
    if path is not None:
        node = planner.subtree(result["root"], path)
        if node is None:
            return jsonify({"stale": True})
        return jsonify({"node": planner.trim(node, 1)})
    if reveal:
        return jsonify(planner.reveal_answer(result, reveal))
    return jsonify({
        "tree": {**result, "root": planner.trim(result["root"], 2), "index": planner.index_listing(result["index"])},
        "version": version,
    })


@bp.route("/api/crafts/<cpu>/steps", methods=["GET"])
@auth.viewer_required
def crafts_steps_get(cpu):
    """How far each step of a busy CPU's job has got, for the live tree:
    {steps: {item key: {total, left, crafting, moved_at, state, and for a
    held-up step since, machines, with}}, version, stall_seconds} - see
    bottlenecks.steps(). {steps: null} once the CPU is idle."""
    return jsonify({
        "steps": bottlenecks.steps(cpu),
        "version": job_tree.version(cpu),
        "stall_seconds": config.CRAFT_STALL_SECONDS,
        "now": time.time(),
    })


@bp.route("/api/crafts/job", methods=["GET"])
@auth.viewer_required
def crafts_job_get():
    """The job a link names (?cpu=&job=, see gcm/job_links.py): {state:
    live|ending|ended|gone, cpu}, with started_at (the running job's, to
    find its card) when live, and the history event when ended."""
    named = job_links.parse(request.args)
    if named is None:
        return jsonify({"error": "cpu and job are required"}), 400
    found = job_links.lookup(*named)
    out = {"state": found["state"], "cpu": found["cpu"]}
    if "job" in found:
        out["started_at"] = found["job"]["started_at"]
    if "event" in found:
        out["event"] = found["event"]
    return jsonify(out)


# Most rows /api/crafts/history returns at once.
HISTORY_PAGE_MAX = 100


def _int_arg(name):
    value = request.args.get(name)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


@bp.route("/api/crafts/history", methods=["GET"])
@auth.viewer_required
def crafts_history_get():
    """Finished and stopped jobs, newest first. ?before=<id> pages back
    through older ones, ?after=<id> fetches only newer ones. ?q= is
    an NEI-style search on the item, ?status=auto|incomplete keeps only
    those."""
    limit = _int_arg("limit") or 50
    events, more = store.crafts.history(
        before=_int_arg("before"),
        after=_int_arg("after"),
        limit=max(1, min(limit, HISTORY_PAGE_MAX)),
        query=request.args.get("q", "")[:200],
        status=request.args.get("status"),
    )
    return jsonify({"events": events, "more": more})


STATS_RANGE_SECONDS = {
    "day": 86400,
    "week": 7 * 86400,
    "month": 30 * 86400,
    "all": None,
}


@bp.route("/api/crafts/stats", methods=["GET"])
@auth.viewer_required
def crafts_stats_get():
    """Totals, most crafted items and CPU busy time over ?range=
    day|week|month|all (unknown: week), from the jobs that ended; and the
    machines that held running jobs up the longest (bottlenecks)."""
    range_key = request.args.get("range", "week")
    if range_key not in STATS_RANGE_SECONDS:
        range_key = "week"
    now = time.time()
    seconds = STATS_RANGE_SECONDS[range_key]
    since = None if seconds is None else now - seconds
    stats = craft_stats.summarize(since, now)
    return jsonify({"range": range_key, **stats, "bottlenecks": bottlenecks.summary(since)})


@bp.route("/api/pins", methods=["GET"])
@auth.login_required
def pins_get():
    return jsonify({"pins": store.crafts.pinned_cpus(g.user["id"])})


@bp.route("/api/pins", methods=["POST"])
@auth.login_required
def pins_post():
    user_id = g.user["id"]

    payload = request_body.json_object()
    cpu_name = payload.get("cpu_name")
    if not cpu_name:
        return jsonify({"error": "missing cpu_name"}), 400

    # Pinning only ever means "watch the job currently running on this
    # CPU" - an idle CPU has no job to watch, so this is rejected here
    # (not just discouraged client-side, since anyone could otherwise hit
    # this endpoint directly regardless of what the UI allows).
    with state.crafts_lock:
        jobs = state.crafts.get("jobs", [])
    job = next((j for j in jobs if j.get("name") == cpu_name), None)
    if job is None:
        return jsonify({"error": "unknown cpu_name"}), 404
    if not job.get("busy"):
        return jsonify({"error": "CPU is not currently busy - nothing to pin"}), 400

    store.crafts.pin_cpu(user_id, cpu_name)
    return jsonify({"ok": True})


@bp.route("/api/pins/unpin", methods=["POST"])
@auth.login_required
def pins_unpin():
    user_id = g.user["id"]

    payload = request_body.json_object()
    cpu_name = payload.get("cpu_name")
    if not cpu_name:
        return jsonify({"error": "missing cpu_name"}), 400

    store.crafts.unpin_cpu(user_id, cpu_name)
    return jsonify({"ok": True})


@bp.route("/api/completions", methods=["GET"])
@auth.login_required
def completions_get():
    return jsonify(
        {
            "completions": store.crafts.completions(
                g.user["id"], COMPLETIONS_MAX_AGE_SECONDS
            )
        }
    )


@bp.route("/api/completions/<int:completion_id>/ack", methods=["POST"])
@auth.login_required
def completions_ack(completion_id):
    store.crafts.acknowledge_completion(g.user["id"], completion_id)
    return jsonify({"ok": True})


@bp.route("/api/completions/ack-all", methods=["POST"])
@auth.login_required
def completions_ack_all():
    store.crafts.acknowledge_all_completions(g.user["id"])
    return jsonify({"ok": True})
