"""Meteors: the Blood Magic meteor controller (meteor.lua, from the
gtnh-meteor-oc scripts, not this repository's oc/) on its own computer.

It reports to POST /api/meteor/report every few seconds: its state, the
LP, each meteor type's stock and why it is or isn't summoning, and the
results of commands. The reply carries the config the site wants it to
run (when it runs an older revision) and any commands queued from the
page. The config is the site's: meteor.lua caches it beside meteor.cfg
and only falls back to meteor.cfg if the site has none. The first report
with no config stored here seeds it from what the computer runs.

The config lives in app.db's settings table under one key, so this adds
no schema: the upstream image runs on the same data directory. The
computer's reports and the command queue are in memory, like
gcm/agents.py: a report refills them within seconds of a restart."""

import copy
import threading
import time

from gcm import store, webhooks

SETTINGS_KEY = "meteor_config"

REPORT_SECONDS = 10
OFFLINE_AFTER_SECONDS = 6 * REPORT_SECONDS
PICKUP_TIMEOUT_SECONDS = 120
RESULT_TIMEOUT_SECONDS = 600
COMMAND_SHOWN_SECONDS = 1800
EVENTS_KEPT = 200
# Events older than this when they arrive (a computer catching up after
# being offline) go to the log but not to the webhooks.
NOTIFY_WITHIN_SECONDS = 120

MAX_TYPES = 80  # every meteor in the pack (about 55 in 2.9) and room for more
MAX_MATERIALS = 32
MAX_TEXT = 64

# Commands the page may queue: action -> whether it names a type.
ACTIONS = {
    "pause": False,
    "resume": False,
    "clear_stuck": False,
    "summon": True,
    "cancel_summon": False,
    "reload": False,
    "save_stats": False,
    "use_local_config": False,
}


def _int(lo, hi, nullable=False):
    return ("int", lo, hi, nullable)


def _num(lo, hi, nullable=False):
    return ("num", lo, hi, nullable)


_BOOL = ("bool",)
_TEXT = ("text", False)
_TEXT_OR_NULL = ("text", True)
_LIST = ("list",)

# Every field a meteor type may have, as meteor.lua reads it. Anything
# else in what a computer sends is dropped.
TYPE_FIELDS = {
    "name": _TEXT,
    "meteor": _TEXT,
    "enabled": _BOOL,
    "color": _int(0, 15),
    "kind": ("enum", (None, "filler", "every")),
    "every": _int(1, 1000, True),
    "cost": _int(0, 10**13),
    "target": _int(0, 10**13, True),
    "dust": _TEXT_OR_NULL,
    "focus": _TEXT,
    "ore": _LIST,
    "site": _LIST,
    "minGap": _int(0, 30 * 86400, True),
    "danger": _num(0, 1, True),
    "bufferMin": _int(0, 10**12, True),
    "bufferMax": _int(0, 10**12, True),
    "dustPerOre": _num(0.001, 1000, True),
    "lockDustPerOre": _BOOL,
    # mining timings for this type; empty = the global setting (idle: learned from past runs)
    "idle": _int(10, 3600, True),
    "mineMax": _int(60, 86400, True),
    "minInflow": _int(1, 10**6, True),
    # false: a hard limit, the type sits out the "keep cycling" round robin at target
    "lazy": _BOOL,
}
TYPE_DEFAULTS = {"enabled": True, "kind": None, "ore": [], "site": [], "lockDustPerOre": False, "lazy": True}

# meteor.lua's CFG values the page may change. Hardware (component
# prefixes, sides) stays in meteor.cfg: a wrong one there is fixed at
# the computer.
SETTING_FIELDS = {
    "poll": _num(1, 60),
    "fastPoll": _num(0.2, 10),
    "pulse": _num(0.1, 10),
    "lpMargin": _int(0, 10**13),
    "danger": _num(0, 1),
    "lazy": _BOOL,
    "cpuLists": _BOOL,
    "requireLP": _BOOL,
    "minGap": _int(0, 30 * 86400, True),
    "cooldown": _int(0, 86400),
    "boreDelay": _int(0, 3600),
    "requestTimeout": _int(60, 86400),
    "noOreTimeout": _int(60, 86400),
    "mineMax": _int(60, 86400),
    "minInflow": _int(1, 10**6),
    "calibrationRuns": _int(1, 100),
}

# How the focus reaches the ritual. "colors": one export bus per type,
# each on its own bundled colour (type.color). "single": one export bus
# whose filter meteor.lua sets to the type's focus before pulsing
# bus_color.
BUS_FIELDS = {
    "mode": ("enum", ("colors", "single")),
    "color": _int(0, 15),
}
BUS_DEFAULTS = {"mode": "colors", "color": 0}

_lock = threading.Lock()
_status = {}       # the computer's latest report, cleaned, plus received_at
_events = []       # {at, text}, oldest first
_commands = {}     # id -> command
_next_id = 1


def reset():
    global _next_id
    with _lock:
        _status.clear()
        _events.clear()
        _commands.clear()
        _next_id = 1


# ---------------------------------------------------------------- config

def _clean_value(spec, value, where):
    """(value, None) or (None, error)."""
    kind = spec[0]
    if kind == "bool":
        if isinstance(value, bool):
            return value, None
        return None, f"{where} must be true or false"
    if kind == "enum":
        if value in spec[1]:
            return value, None
        return None, f"{where} must be one of " + ", ".join("none" if v is None else v for v in spec[1])
    if kind == "text":
        if value is None or value == "":
            if spec[1]:
                return None, None
            return None, f"{where} is required"
        if not isinstance(value, str):
            return None, f"{where} must be text"
        value = value.strip()
        if not value and not spec[1]:
            return None, f"{where} is required"
        if len(value) > MAX_TEXT:
            return None, f"{where} is longer than {MAX_TEXT} characters"
        return value or None, None
    if kind == "list":
        if value is None:
            return [], None
        if isinstance(value, str):
            value = [v for v in value.split(",")]
        if not isinstance(value, list):
            return None, f"{where} must be a list of names"
        out = []
        for v in value:
            if not isinstance(v, str):
                return None, f"{where} must be a list of names"
            v = v.strip()
            if not v:
                continue
            if len(v) > MAX_TEXT:
                return None, f"{where}: {v[:20]}... is too long"
            if v not in out:
                out.append(v)
        if len(out) > MAX_MATERIALS:
            return None, f"{where} has more than {MAX_MATERIALS} names"
        return out, None
    _, lo, hi, nullable = spec
    if value is None or value == "":
        if nullable:
            return None, None
        return None, f"{where} is required"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, f"{where} must be a number"
    if value != value or value in (float("inf"), float("-inf")):
        return None, f"{where} must be a number"
    if kind == "int":
        if value != int(value):
            return None, f"{where} must be a whole number"
        value = int(value)
    if not lo <= value <= hi:
        return None, f"{where} must be between {lo:g} and {hi:g}"
    return value, None


def _clean_fields(fields, raw, where):
    out = {}
    for key, spec in fields.items():
        if key not in raw:
            continue
        value, error = _clean_value(spec, raw[key], f"{where}{key}")
        if error:
            return None, error
        out[key] = value
    return out, None


def clean_type(raw, where="type"):
    """A meteor type checked field by field: (type, None) or (None,
    error)."""
    if not isinstance(raw, dict):
        return None, f"{where} must be an object"
    t, error = _clean_fields(TYPE_FIELDS, raw, f"{where} ")
    if error:
        return None, error
    for key, default in TYPE_DEFAULTS.items():
        t.setdefault(key, copy.copy(default))
    name = t.get("name") or "?"
    for key in ("name", "meteor", "focus", "cost", "color"):
        if t.get(key) is None:
            return None, f"{name}: {key} is required"
    if t["kind"] is None:
        for key in ("dust", "target"):
            if t.get(key) is None:
                return None, f"{name}: a product type needs {key} (or make it a filler / every type)"
        if not t["ore"]:
            return None, f"{name}: a product type needs at least one ore material"
    if t["kind"] == "every" and not t.get("every"):
        return None, f"{name}: an every type needs every (meteors between its turns)"
    if t.get("bufferMax") is not None and t.get("bufferMin") is not None and t["bufferMax"] < t["bufferMin"]:
        return None, f"{name}: bufferMax is below bufferMin"
    if t["kind"] is not None:
        # meteor.lua ignores these on kinds; don't keep stale ones around.
        for key in ("dust", "target", "ore"):
            t.pop(key, None)
        t["ore"] = []
    if t["kind"] != "every":
        t.pop("every", None)
    return {k: v for k, v in t.items() if v is not None or k == "kind"}, None


def clean_config(raw):
    """A whole config, as the page or a seeding computer sends it:
    (config, None) or (None, error)."""
    if not isinstance(raw, dict):
        return None, "config must be an object"
    types_raw = raw.get("types")
    if not isinstance(types_raw, list) or not types_raw:
        return None, "config needs at least one meteor type"
    if len(types_raw) > MAX_TYPES:
        return None, f"at most {MAX_TYPES} meteor types"
    types, names = [], set()
    for k, tr in enumerate(types_raw):
        t, error = clean_type(tr, f"type {k + 1}")
        if error:
            return None, error
        if t["name"].lower() in names:
            return None, f"two types are called {t['name']}"
        names.add(t["name"].lower())
        types.append(t)
    settings, error = _clean_fields(SETTING_FIELDS, raw.get("settings") or {}, "setting ")
    if error:
        return None, error
    bus, error = _clean_fields(BUS_FIELDS, raw.get("bus") or {}, "bus ")
    if error:
        return None, error
    bus = {**BUS_DEFAULTS, **bus}
    if bus["mode"] == "colors":
        seen = {}
        for t in types:
            if t["enabled"] and t["color"] in seen:
                return None, (f"{t['name']} and {seen[t['color']]} share bundled colour {t['color']}: "
                              "one pulse would fire both export buses")
            seen.setdefault(t["color"], t["name"])
    return {"types": types, "settings": settings, "bus": bus}, None


def stored():
    """{rev, config, updated_by, updated_at}, or None before any."""
    value = store.settings.load().get(SETTINGS_KEY)
    return value if isinstance(value, dict) and isinstance(value.get("config"), dict) else None


def save_config(raw, by, base_rev=None):
    """Saves a config from the page as the next revision. base_rev, if
    given, must be the revision the page edited, so two people editing
    at once don't silently undo each other. Returns (entry, None) or
    (None, error)."""
    config, error = clean_config(raw)
    if error:
        return None, error
    with _lock:
        current = stored()
        rev = current["rev"] if current else 0
        if base_rev is not None and base_rev != rev:
            return None, "someone else changed the meteor config meanwhile - reload and try again"
        entry = {"rev": rev + 1, "config": config, "updated_by": by, "updated_at": time.time()}
        store.settings.save({SETTINGS_KEY: entry})
    _event(f"config revision {rev + 1} saved by {by}")
    return entry, None


def forget_config(by):
    with _lock:
        store.settings.save({SETTINGS_KEY: None})
    _event(f"site config dropped by {by}: the computer's meteor.cfg seeds it again")


# ---------------------------------------------------------------- reports

def _notify(text):
    """The computer's events worth a webhook (gcm/webhooks.py, "meteors"):
    a summon, a meteor mined out, stuck, an error. Landing and idle aren't
    posted: one meteor shouldn't be four messages."""
    text = text[:300]
    if text.startswith("REQUESTED: "):
        what = text[len("REQUESTED: "):]
        what = what[len("pulsed "):] if what.startswith("pulsed ") else what
        webhooks.meteor_event("Meteor summoned", f"{what} is on its way.", "good")
    elif text.startswith("COOLDOWN: "):
        webhooks.meteor_event("Meteor done", text[len("COOLDOWN: "):], "good")
    elif text.startswith("STUCK: "):
        webhooks.meteor_event("Meteor controller stuck", text[len("STUCK: "):], "bad")
    elif text.startswith(("error", "can't summon")):
        webhooks.meteor_event("Meteor controller problem", text, "warn")


def _event(text, at=None):
    with _lock:
        _events.append({"at": at or time.time(), "text": text[:300]})
        del _events[:-EVENTS_KEPT]


def _text(v, limit=MAX_TEXT):
    return v[:limit] if isinstance(v, str) else None


def _number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


_TYPE_STATUS_NUMBERS = ("dust", "ore", "site", "focus", "eff", "target", "fill", "runs", "yield", "ore_rate",
                        "low", "last_summon_ago", "gap_left", "every_left", "ratio", "cost")
_REPORT_NUMBERS = ("lp", "lp_rate", "lp_need", "mem_free", "mem_total", "uptime", "poll", "rev", "state_for")


def _clean_report(report):
    out = {k: _number(report.get(k)) for k in _REPORT_NUMBERS}
    out.update({
        "state": _text(report.get("state"), 16),
        "msg": _text(report.get("msg"), 300),
        "ritual": _text(report.get("ritual"), 120),
        "version": _text(report.get("version"), 32),
        "current": _text(report.get("current")),
        "paused": report.get("paused") is True,
        "dry": report.get("dry") is True,
        "bores": report.get("bores") is True,
        "forced": _text(report.get("forced")),
        "pending_rev": _number(report.get("pending_rev")),
        "bus": None,
        "error": _text(report.get("error"), 300),
    })
    bus = report.get("bus")
    if isinstance(bus, dict):
        out["bus"] = {"mode": _text(bus.get("mode"), 16), "ok": bus.get("ok") is True,
                      "side": _number(bus.get("side")), "error": _text(bus.get("error"), 200)}
    types = []
    for t in report.get("types") or []:
        if not isinstance(t, dict) or not isinstance(t.get("name"), str):
            continue
        row = {k: _number(t.get(k)) for k in _TYPE_STATUS_NUMBERS}
        row.update({
            "name": _text(t["name"]),
            "why": _text(t.get("why"), 200),
            "focus_msg": _text(t.get("focus_msg"), 200),
            "off": t.get("off") is True,
            "calibrated": t.get("calibrated") is True,
            "kind": _text(t.get("kind"), 16),
        })
        types.append(row)
        if len(types) >= MAX_TYPES:
            break
    out["types"] = types
    return out


def report(payload):
    """A report from meteor.lua; returns the reply for it."""
    now = time.time()
    address = _text(payload.get("address"))
    clean = _clean_report(payload)
    for e in (payload.get("events") or [])[:50]:
        if isinstance(e, dict) and isinstance(e.get("text"), str):
            ago = _number(e.get("ago")) or 0
            _event(e["text"], now - max(0, ago))
            if ago <= NOTIFY_WITHIN_SECONDS:
                _notify(e["text"])

    with _lock:
        for done in (payload.get("done") or [])[:50]:
            if not isinstance(done, dict):
                continue
            cmd = _commands.get(done.get("id"))
            if cmd and cmd["done_at"] is None:
                cmd.update(done_at=now, ok=done.get("ok") is True, message=_text(done.get("message"), 200))
        _status.clear()
        _status.update(clean, address=address, received_at=now)

    reply = {}
    current = stored()
    rev = _number(payload.get("rev")) or 0
    if current is None and isinstance(payload.get("config"), dict):
        config, error = clean_config(payload["config"])
        if error:
            with _lock:
                _status["seed_error"] = error
        else:
            entry = {"rev": 1, "config": config, "updated_by": "the meteor computer", "updated_at": now}
            store.settings.save({SETTINGS_KEY: entry})
            _event("config seeded from the meteor computer's meteor.cfg")
            reply["rev"], reply["seeded"] = 1, True
            current = None  # seeded: nothing to send back
    elif current is not None:
        reply["rev"] = current["rev"]
        if rev != current["rev"]:
            reply["config"] = current["config"]

    with _lock:
        commands = []
        for cmd in sorted(_commands.values(), key=lambda c: c["id"]):
            if cmd["sent_at"] is None and cmd["done_at"] is None:
                if now - cmd["queued_at"] > PICKUP_TIMEOUT_SECONDS:
                    cmd.update(done_at=now, ok=False, message="the meteor computer didn't pick it up")
                    continue
                cmd["sent_at"] = now
                commands.append({"id": cmd["id"], "action": cmd["action"], "type": cmd["type"]})
        if commands:
            reply["commands"] = commands
    reply["every"] = REPORT_SECONDS
    return reply


def queue(action, type_name, by):
    """Queues a command for the meteor computer: (id, None) or (None,
    error)."""
    global _next_id
    if action not in ACTIONS:
        return None, "unknown action"
    if ACTIONS[action]:
        current = stored()
        names = [t["name"] for t in current["config"]["types"]] if current else [
            t["name"] for t in _status.get("types", [])]
        if type_name not in names:
            return None, "unknown meteor type"
    else:
        type_name = None
    if not online():
        return None, "the meteor computer isn't reporting"
    with _lock:
        cmd_id = _next_id
        _next_id += 1
        _commands[cmd_id] = {"id": cmd_id, "action": action, "type": type_name, "by": by,
                             "queued_at": time.time(), "sent_at": None, "done_at": None,
                             "ok": None, "message": None}
    if action == "use_local_config":
        forget_config(by)
    return cmd_id, None


def online(now=None):
    now = now or time.time()
    received = _status.get("received_at")
    return bool(received) and now - received <= OFFLINE_AFTER_SECONDS


def snapshot(now=None):
    """Everything the Meteors tab shows."""
    now = now or time.time()
    with _lock:
        for cmd in _commands.values():
            if cmd["done_at"] is None and cmd["sent_at"] and now - cmd["sent_at"] > RESULT_TIMEOUT_SECONDS:
                cmd.update(done_at=now, ok=False, message="no answer from the meteor computer")
        for cmd_id in [i for i, c in _commands.items()
                       if c["done_at"] is not None and now - c["done_at"] > COMMAND_SHOWN_SECONDS]:
            del _commands[cmd_id]
        status = copy.deepcopy(_status) or None
        events = list(reversed(_events[-60:]))
        commands = sorted((dict(c) for c in _commands.values()), key=lambda c: -c["id"])
    current = stored()
    return {
        "now": now,
        "online": online(now),
        "status": status,
        "config": current,
        "events": events,
        "commands": commands,
        "fields": {
            "type": sorted(TYPE_FIELDS),
            "settings": sorted(SETTING_FIELDS),
        },
    }
