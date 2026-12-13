"""This fork: things the page watches outside the ME network.

- The game server's world backups (config.SERVER_BACKUPS_DIR, the zips
  ServerUtilities writes): the newest one, for the page's "last backup",
  and a webhook when they're overdue (more than twice
  config.SERVER_BACKUP_EVERY without a new one) and when they're back.
- The meteor computer (gcm/meteor.py): a webhook when it stops reporting
  and when it's back.

One background thread checks both once a minute."""

import logging
import os
import threading
import time

from gcm import config, meteor, webhooks

log = logging.getLogger(__name__)

CHECK_SECONDS = 60
# Slack on top of twice the interval: a backup of a big world takes minutes.
OVERDUE_SLACK_SECONDS = 600

_thread = None
_state = {"backup_overdue": None, "meteor_online": None, "backup_seen": None, "backup_pending": None}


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
    return {
        "name": name,
        "at": at,
        "age_seconds": age,
        "bytes": size,
        "count": len(zips),
        "total_bytes": sum(z[2] for z in zips),
        "every_seconds": every,
        "overdue": age > 2 * every + OVERDUE_SLACK_SECONDS,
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
