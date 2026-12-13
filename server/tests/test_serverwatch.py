"""This fork: the last world backup and the meteor/backup webhooks
(gcm/serverwatch.py, gcm/meteor.py)."""

import os
import time

from gcm import config, meteor, serverwatch


def _zip(folder, name, age, size=10):
    path = folder / name
    path.write_bytes(b"x" * size)
    t = time.time() - age
    os.utime(path, (t, t))


def test_no_folder_means_no_status(client, monkeypatch):
    monkeypatch.setattr(config, "SERVER_BACKUPS_DIR", "")
    assert client.get("/api/server/backup").get_json() == {"configured": False}


def test_newest_backup(client, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SERVER_BACKUPS_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SERVER_BACKUP_EVERY", 1800)
    _zip(tmp_path, "2026-12-12-20-32-37.zip", 3600, 5)
    _zip(tmp_path, "2026-12-12-21-02-38.zip", 600, 7)
    (tmp_path / "notes.txt").write_text("not a backup")
    data = client.get("/api/server/backup").get_json()
    assert data["configured"] and data["name"] == "2026-12-12-21-02-38.zip"
    assert data["count"] == 2 and data["bytes"] == 7 and data["total_bytes"] == 12
    assert 590 < data["age_seconds"] < 700 and data["overdue"] is False


def test_overdue_and_back_post_once(monkeypatch, tmp_path, webhook_events):
    monkeypatch.setattr(config, "SERVER_BACKUPS_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SERVER_BACKUP_EVERY", 1800)
    serverwatch.reset()
    _zip(tmp_path, "old.zip", 10000)
    serverwatch.check()          # first look: noted, not posted
    serverwatch.check()
    assert webhook_events == []
    serverwatch.reset()
    _zip(tmp_path, "old.zip", 100)
    serverwatch.check()
    _zip(tmp_path, "old.zip", 10000)
    serverwatch.check()
    serverwatch.check()
    assert [e["title"] for e in webhook_events] == ["World backups overdue"]
    _zip(tmp_path, "new.zip", 5)
    serverwatch.check()
    assert [e["title"] for e in webhook_events][-1] == "World backups are back"


def test_meteor_offline_and_back(monkeypatch, webhook_events):
    monkeypatch.setattr(config, "SERVER_BACKUPS_DIR", "")
    serverwatch.reset()
    serverwatch.check()          # never reported: nothing
    assert webhook_events == []
    meteor.report({"state": "IDLE", "rev": 0})
    serverwatch.check()
    later = time.time() + meteor.OFFLINE_AFTER_SECONDS + 5
    serverwatch.check(later)
    meteor.report({"state": "IDLE", "rev": 0})
    serverwatch.check()
    assert [e["title"] for e in webhook_events] == ["Meteor computer offline", "Meteor computer back"]


def test_meteor_events_reach_the_webhook(client, api_headers, webhook_events):
    events = [
        {"ago": 1, "text": "REQUESTED: pulsed Tiberium"},
        {"ago": 1, "text": "MINING: Tiberium landed after 0:05 (LP drop)"},
        {"ago": 1, "text": "COOLDOWN: Tiberium: mined out, ~900 ore"},
        {"ago": 1, "text": "STUCK: Tiberium requested 1:00:00 ago"},
        {"ago": 1, "text": "can't summon Tungsten: no export bus"},
        {"ago": 1, "text": "IDLE: idle - nothing due"},
        {"ago": 3600, "text": "REQUESTED: pulsed Old one"},
    ]
    client.post("/api/meteor/report", json={"state": "IDLE", "rev": 0, "events": events}, headers=api_headers)
    got = [(e["event"], e["title"], e["tone"]) for e in webhook_events]
    assert got == [
        ("meteors", "Meteor summoned", "good"),
        ("meteors", "Meteor done", "good"),
        ("meteors", "Meteor controller stuck", "bad"),
        ("meteors", "Meteor controller problem", "warn"),
    ]
    assert webhook_events[0]["body"] == "Tiberium is on its way."
    assert webhook_events[0]["url"].endswith("/meteors")


def test_each_new_backup_posts_once_finished(monkeypatch, tmp_path, webhook_events):
    monkeypatch.setattr(config, "SERVER_BACKUPS_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SERVER_BACKUP_EVERY", 1800)
    serverwatch.reset()
    _zip(tmp_path, "a.zip", 900)
    serverwatch.check()          # newest at start: not posted
    _zip(tmp_path, "b.zip", 1, 5)
    serverwatch.check()          # still being written?
    _zip(tmp_path, "b.zip", 1, 9)
    serverwatch.check()          # it grew: wait
    assert webhook_events == []
    serverwatch.check()          # same size: done
    serverwatch.check()
    assert [(e["event"], e["title"]) for e in webhook_events] == [("backup_done", "World backup done")]
    assert webhook_events[0]["body"].startswith("b.zip")


def test_backups_not_overdue_while_nobody_is_online(monkeypatch, tmp_path, webhook_events):
    monkeypatch.setattr(config, "SERVER_BACKUPS_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SERVER_BACKUP_EVERY", 1800)
    monkeypatch.setattr(config, "SERVER_STATUS_ADDR", "mc.example.test:25565")
    players = {"online": 0, "max": 20}
    monkeypatch.setattr(serverwatch, "ping_players", lambda addr=None: dict(players))
    serverwatch.reset()
    _zip(tmp_path, "old.zip", 5 * 3600)
    t = time.time()
    serverwatch.check(t)
    serverwatch.check(t + 60)
    status = serverwatch.backup_status(t + 60)
    assert status["overdue"] is False and status["paused"] is True
    players["online"] = 2          # someone joins: the wait starts now
    serverwatch.check(t + 120)
    assert serverwatch.backup_status(t + 120)["overdue"] is False
    serverwatch.check(t + 120 + 2 * 1800 + 700)
    assert [e["title"] for e in webhook_events] == ["World backups overdue"]


def test_ping_failure_keeps_counting(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SERVER_BACKUPS_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SERVER_STATUS_ADDR", "mc.example.test:25565")

    def down(addr=None):
        raise OSError("refused")
    monkeypatch.setattr(serverwatch, "ping_players", down)
    serverwatch.reset()
    _zip(tmp_path, "old.zip", 5 * 3600)
    serverwatch.check()
    status = serverwatch.backup_status()
    assert status["overdue"] is True and status["paused"] is False
    assert status["players"]["error"] == "refused"


def test_server_list_ping_against_a_fake_server():
    import json as _json
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        conn, _ = srv.accept()
        with conn:
            conn.recv(1024)
            body = _json.dumps({"version": {"name": "1.7.10", "protocol": 5},
                                "players": {"max": 20, "online": 3}}).encode()
            inner = serverwatch._varint(0) + serverwatch._varint(len(body)) + body
            conn.sendall(serverwatch._varint(len(inner)) + inner)
    th = threading.Thread(target=serve, daemon=True)
    th.start()
    try:
        assert serverwatch.ping_players(f"127.0.0.1:{port}") == {"online": 3, "max": 20}
    finally:
        th.join(5)
        srv.close()
