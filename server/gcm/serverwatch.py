"""This fork: things the page watches outside the ME network.

- The game server's world backups (config.SERVER_BACKUPS_DIR, the zips
  ServerUtilities writes): the newest one, for the page's "last backup",
  and a webhook when they're overdue (more than twice
  config.SERVER_BACKUP_EVERY without a new one) and when they're back.
  ServerUtilities skips backups while nobody is online, so with
  config.SERVER_STATUS_ADDR set they're never overdue while the server is
  empty, and the wait only counts from when players were back on.
- The meteor computer (gcm/meteor.py): a webhook when it stops reporting
  and when it's back.

One background thread checks both once a minute."""

import logging
import json
import os
import socket
import struct
import threading
import time

from gcm import config, meteor, webhooks

log = logging.getLogger(__name__)

CHECK_SECONDS = 60
# Slack on top of twice the interval: a backup of a big world takes minutes.
OVERDUE_SLACK_SECONDS = 600

_thread = None
STATUS_TIMEOUT_SECONDS = 5
_state = {"backup_overdue": None, "meteor_online": None, "backup_seen": None, "backup_pending": None}
# The last status ping: {"at", "online", "max"} or {"at", "error"}; and
# since when players have been online (None while the server is empty).
_players = {"last": None, "online_since": None}


def _varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def _read_varint(sock):
    n = shift = 0
    while True:
        b = sock.recv(1)
        if not b:
            raise OSError("connection closed")
        n |= (b[0] & 0x7F) << shift
        if not b[0] & 0x80:
            return n
        shift += 7
        if shift > 35:
            raise OSError("bad varint")


def _recv_exact(sock, n):
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise OSError("connection closed")
        data += chunk
    return data


def ping_players(addr=None):
    """The game server's player count, by the server list ping (protocol
    of 1.7): {"online": n, "max": m}. Raises OSError/ValueError."""
    addr = addr or config.SERVER_STATUS_ADDR
    host, _, port = addr.rpartition(":")
    if not host:
        host, port = addr, "25565"
    port = int(port)
    with socket.create_connection((host, port), timeout=STATUS_TIMEOUT_SECONDS) as sock:
        sock.settimeout(STATUS_TIMEOUT_SECONDS)
        h = host.encode()
        hs = _varint(0) + _varint(5) + _varint(len(h)) + h + struct.pack(">H", port) + _varint(1)
        sock.sendall(_varint(len(hs)) + hs + _varint(1) + _varint(0))
        _read_varint(sock)                       # packet length
        if _read_varint(sock) != 0:
            raise ValueError("not a status response")
        size = _read_varint(sock)
        if size > 1 << 20:
            raise ValueError("status response too big")
        players = json.loads(_recv_exact(sock, size).decode("utf-8")).get("players") or {}
    return {"online": int(players.get("online", 0)), "max": int(players.get("max", 0))}


def _update_players(now):
    if not config.SERVER_STATUS_ADDR:
        _players.update(last=None, online_since=None)
        return
    try:
        p = ping_players()
    except (OSError, ValueError) as e:
        # Can't tell: keep counting as before rather than raise or hide an alarm.
        _players["last"] = {"at": now, "error": str(e)[:200]}
        return
    _players["last"] = {"at": now, **p}
    if p["online"] <= 0:
        _players["online_since"] = None
    elif _players["online_since"] is None:
        _players["online_since"] = now


def backup_status(now=None):
    """The newest backup, or None when no folder is set. Never raises:
    a folder that can't be read comes back as {"error": ...}."""
    folder = config.SERVER_BACKUPS_DIR
    if not folder:
        return None
    now = now or time.time()
    every = config.SERVER_BACKUP_EVERY
    try:
        zips = []
        with os.scandir(folder) as entries:
            for e in entries:
                if e.is_file() and e.name.lower().endswith(".zip"):
                    st = e.stat()
                    zips.append((st.st_mtime, e.name, st.st_size))
    except OSError as e:
        return {"error": f"can't read the backups folder: {e.strerror or e}", "every_seconds": every}
    if not zips:
        return {"count": 0, "every_seconds": every, "overdue": True, "age_seconds": None}
    zips.sort()
    at, name, size = zips[-1]
    age = max(0, now - at)
    # How long backups have been due: with player counts, only the time
    # players have been on since the last one (ServerUtilities skips them
    # on an empty server).
    waited = age
    last = _players["last"]
    paused = False
    if last and "online" in last:
        since = _players["online_since"]
        if since is None:
            waited, paused = 0, True
        else:
            waited = min(age, now - since)
    return {
        "name": name,
        "at": at,
        "age_seconds": age,
        "bytes": size,
        "count": len(zips),
        "total_bytes": sum(z[2] for z in zips),
        "every_seconds": every,
        "overdue": waited > 2 * every + OVERDUE_SLACK_SECONDS,
        "paused": paused,
        "players": last,
    }


def _ago(seconds):
    seconds = int(seconds)
    if seconds < 3600:
        return f"{seconds // 60} min"
    if seconds < 86400:
        return f"{seconds // 3600} h {seconds % 3600 // 60} min"
    return f"{seconds // 86400} d {seconds % 86400 // 3600} h"


def check(now=None):
    """One round of checks; posts a webhook on each change. The first
    round only notes how things are, so a restart of this server doesn't
    post anything."""
    now = now or time.time()
    _update_players(now)
    status = backup_status(now)
    if status is not None and "error" not in status:
        overdue = bool(status["overdue"])
        before = _state["backup_overdue"]
        if before is not None and overdue != before:
            if overdue:
                last = (f"the last one was {_ago(status['age_seconds'])} ago" if status["age_seconds"] is not None
                        else "there are none in the folder")
                webhooks.backup_event("World backups overdue",
                                      f"No new world backup for over {_ago(2 * status['every_seconds'])}: {last}.",
                                      "bad")
            else:
                webhooks.backup_event("World backups are back",
                                      f"New world backup {status['name']} ({status['bytes'] / 1024**3:.2f} GB).",
                                      "good")
        _state["backup_overdue"] = overdue
        _new_backup(status)

    online = meteor.online(now)
    before = _state["meteor_online"]
    if before is not None and online != before:
        if online:
            webhooks.meteor_event("Meteor computer back", "The meteor computer is reporting again.", "good")
        else:
            webhooks.meteor_event("Meteor computer offline",
                                  f"No report from the meteor computer for over {meteor.OFFLINE_AFTER_SECONDS} s "
                                  "(power, chunk loading, or the script stopped).", "bad")
    # Only a computer that has reported since this server started counts:
    # none at all isn't news.
    if online or before is not None:
        _state["meteor_online"] = online


def _new_backup(status):
    """A post for each new backup ("backup_done"), once it's finished: a
    zip is written over a minute or more, so a new one is posted when its
    size hasn't changed since the check before. The backup that's newest
    when this server starts isn't posted."""
    name = status.get("name")
    if not name:
        return
    if _state["backup_seen"] is None:
        _state["backup_seen"] = name
        return
    if name == _state["backup_seen"]:
        return
    pending = _state["backup_pending"]
    if pending and pending[0] == name and pending[1] == status["bytes"]:
        _state["backup_seen"], _state["backup_pending"] = name, None
        webhooks.backup_done_event(
            "World backup done",
            f"{name} ({status['bytes'] / 1024**3:.2f} GB). {status['count']} kept, "
            f"{status['total_bytes'] / 1024**3:.1f} GB in all.",
        )
    else:
        _state["backup_pending"] = (name, status["bytes"])


def reset():
    _state.update(backup_overdue=None, meteor_online=None, backup_seen=None, backup_pending=None)
    _players.update(last=None, online_since=None)


def _run():
    while True:
        try:
            check()
        except Exception:
            log.exception("server watch check failed")
        time.sleep(CHECK_SECONDS)


def start():
    global _thread
    if _thread is None:
        _thread = threading.Thread(target=_run, name="server-watch", daemon=True)
        _thread.start()
