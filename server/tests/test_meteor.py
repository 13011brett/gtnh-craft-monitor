from conftest import login_as

from gcm import meteor

TYPES = [
    {"name": "Tiberium", "meteor": "NaquadahPure", "color": 0, "cost": 25000000, "target": 100000,
     "dust": "Tiberium Dust", "focus": "Crystal Mainframe", "ore": ["Tiberium"],
     "site": ["Tiberium", "Enriched Naquadah"], "dustPerOre": 2, "bufferMin": 256, "enabled": True},
    {"name": "OW ores", "meteor": "LegacyOWMeteor", "color": 10, "kind": "filler", "cost": 300000,
     "focus": "Emitter (LV)", "site": ["Mica"], "minGap": 1800, "enabled": True},
    {"name": "Asteroid", "meteor": "AsteroidLateGameOres", "color": 11, "kind": "every", "every": 5,
     "cost": 100000000, "focus": "Elite Mass Fabricator II", "site": ["Neutronium"], "enabled": False},
]


def report(client, api_headers, **extra):
    body = {"address": "ab0d6f46-0000", "state": "IDLE", "msg": "ready", "lp": 1.5e8, "rev": 0,
            "types": [{"name": "Tiberium", "dust": 5000, "ore": 100, "why": "buffer ok"}]}
    body.update(extra)
    response = client.post("/api/meteor/report", json=body, headers=api_headers)
    assert response.status_code == 200
    return response.get_json()


def test_first_report_seeds_the_config(client, api_headers):
    reply = report(client, api_headers, config={"types": TYPES, "settings": {"lpMargin": 5000000}})
    assert reply["rev"] == 1 and reply["seeded"] is True and "config" not in reply
    entry = meteor.stored()
    assert [t["name"] for t in entry["config"]["types"]] == ["Tiberium", "OW ores", "Asteroid"]
    assert entry["config"]["bus"] == {"mode": "colors", "color": 0}
    # Running rev 1 now: nothing more to send.
    assert "config" not in report(client, api_headers, rev=1)


def test_a_saved_config_goes_to_the_computer(client, api_headers):
    report(client, api_headers, config={"types": TYPES})
    login_as(client, "op", "operator")
    config = meteor.stored()["config"]
    config["types"][0]["target"] = 200000
    config["bus"] = {"mode": "single", "color": 4}
    response = client.put("/api/meteor/config", json={"config": config, "base_rev": 1})
    assert response.status_code == 200, response.get_json()
    reply = report(client, api_headers, rev=1)
    assert reply["rev"] == 2
    assert reply["config"]["types"][0]["target"] == 200000
    assert reply["config"]["bus"]["mode"] == "single"
    # A stale edit is refused.
    response = client.put("/api/meteor/config", json={"config": config, "base_rev": 1})
    assert response.status_code == 400


def test_config_checks(client):
    ok, error = meteor.clean_config({"types": TYPES})
    assert error is None and ok["types"][1]["kind"] == "filler"
    bad = [dict(TYPES[0], dust=None)]
    assert "needs dust" in meteor.clean_config({"types": bad})[1]
    same = [TYPES[0], dict(TYPES[1], color=0)]
    assert "share bundled colour" in meteor.clean_config({"types": same})[1]
    # One bus: colours don't matter.
    assert meteor.clean_config({"types": same, "bus": {"mode": "single", "color": 3}})[1] is None
    assert "two types" in meteor.clean_config({"types": [TYPES[0], TYPES[0]]})[1]
    assert "between" in meteor.clean_config({"types": [dict(TYPES[0], color=16)]})[1]
    assert "number" in meteor.clean_config({"types": TYPES, "settings": {"poll": "fast"}})[1]
    # Unknown fields are dropped, not kept.
    cleaned, _ = meteor.clean_config({"types": [dict(TYPES[0], _dust=[1], off=True)]})
    assert "_dust" not in cleaned["types"][0] and "off" not in cleaned["types"][0]


def test_a_type_can_stop_at_its_target(client, api_headers):
    # Left out, a type keeps cycling with the others; lazy=false is its hard limit.
    cleaned, _ = meteor.clean_config({"types": TYPES})
    assert all(t["lazy"] is True for t in cleaned["types"])
    cleaned, _ = meteor.clean_config({"types": [dict(TYPES[0], lazy=False)]})
    assert cleaned["types"][0]["lazy"] is False
    assert "lazy" in meteor.clean_config({"types": [dict(TYPES[0], lazy="no")]})[1]
    from gcm.mcp import tools

    report(client, api_headers, config={"types": TYPES})
    op = {"id": "op", "display_name": "op", "role": "operator"}
    answer, is_error = tools._run("meteor_update_type", {"type": "Tiberium", "changes": {"lazy": False}}, op)
    assert not is_error and meteor.stored()["config"]["types"][0]["lazy"] is False
    assert report(client, api_headers, rev=1)["config"]["types"][0]["lazy"] is False


def test_viewers_read_operators_change(client, api_headers):
    report(client, api_headers, config={"types": TYPES})
    login_as(client, "v", "viewer")
    data = client.get("/api/meteor").get_json()
    assert data["online"] is True and data["status"]["types"][0]["dust"] == 5000
    assert data["config"]["rev"] == 1
    assert client.post("/api/meteor/command", json={"action": "pause"}).status_code == 403
    assert client.put("/api/meteor/config", json={"config": {"types": TYPES}}).status_code == 403


def test_commands_round_trip(client, api_headers):
    report(client, api_headers, config={"types": TYPES})
    login_as(client, "op", "operator")
    assert client.post("/api/meteor/command", json={"action": "summon", "type": "Nope"}).status_code == 400
    assert client.post("/api/meteor/command", json={"action": "format_disk"}).status_code == 400
    cmd = client.post("/api/meteor/command", json={"action": "summon", "type": "Tiberium"}).get_json()
    reply = report(client, api_headers, rev=1)
    assert reply["commands"] == [{"id": cmd["id"], "action": "summon", "type": "Tiberium"}]
    assert "commands" not in report(client, api_headers, rev=1)  # handed out once
    report(client, api_headers, rev=1, done=[{"id": cmd["id"], "ok": True, "message": "queued next"}],
           events=[{"ago": 2, "text": "pulsed Tiberium"}])
    data = client.get("/api/meteor").get_json()
    assert data["commands"][0]["ok"] is True
    assert data["events"][0]["text"] == "pulsed Tiberium"


def test_use_local_config_forgets_the_site_config(client, api_headers):
    report(client, api_headers, config={"types": TYPES})
    login_as(client, "op", "operator")
    assert client.post("/api/meteor/command", json={"action": "use_local_config"}).status_code == 200
    assert meteor.stored() is None
    reply = report(client, api_headers, rev=1)
    assert reply["commands"][0]["action"] == "use_local_config"
    # Next report (rev 0, from meteor.cfg) seeds again.
    assert report(client, api_headers, rev=0, config={"types": TYPES[:1]})["seeded"] is True


def test_report_needs_the_api_key(client):
    assert client.post("/api/meteor/report", json={}).status_code == 401


def test_mcp_meteor_tools(client, api_headers):
    from gcm.mcp import tools

    report(client, api_headers, config={"types": TYPES})
    op = {"id": "op", "display_name": "op", "role": "operator"}
    viewer = {"id": "v", "display_name": "v", "role": "viewer"}
    answer, is_error = tools._run("meteors", {}, viewer)
    assert not is_error and answer["state"] == "IDLE" and answer["config_revision"] == 1
    answer, is_error = tools._run("meteor_update_type", {"type": "Tiberium", "changes": {"target": 5}}, viewer)
    assert is_error
    answer, is_error = tools._run("meteor_update_type", {"type": "Tiberium", "changes": {"target": 5}}, op)
    assert not is_error and meteor.stored()["config"]["types"][0]["target"] == 5
    answer, is_error = tools._run("meteor_update_type", {"type": "Tiberium", "changes": {"bogus": 1}}, op)
    assert is_error and "unknown field" in answer
    answer, is_error = tools._run("meteor_command", {"action": "summon", "type": "Tiberium"}, op)
    assert not is_error and answer["queued"]


def test_mcp_adds_many_types_in_one_revision(client, api_headers):
    from gcm.mcp import tools

    report(client, api_headers, config={"types": TYPES})
    op = {"id": "op", "display_name": "op", "role": "operator"}
    new = [{"name": f"Pack meteor {n}", "meteor": f"M{n}", "enabled": False, "color": 0, "kind": "filler",
            "cost": 500000, "focus": "Melon", "site": ["Copper"]} for n in range(50)]
    new.append({"name": "Tiberium", "meteor": "NaquadahPure", "enabled": False, "color": 0, "kind": "filler",
                "cost": 1, "focus": "x"})
    answer, is_error = tools._run("meteor_add_types", {"types": new}, op)
    assert not is_error, answer
    assert len(answer["added"]) == 50 and answer["already_there"] == ["Tiberium"]
    stored = meteor.stored()
    assert stored["rev"] == 2 and len(stored["config"]["types"]) == len(TYPES) + 50
    assert stored["config"]["types"][0]["cost"] != 1  # the existing Tiberium is untouched
    answer, is_error = tools._run("meteor_add_types", {"types": [{"name": "Bad", "bogus": 1}]}, op)
    assert is_error and "unknown fields" in answer


def test_a_type_can_have_its_own_mining_timings(client, api_headers):
    # Big meteors pause between bursts of ore: a type's idle/mineMax/minInflow override the
    # global and learned ones, and reach the computer.
    cleaned, error = meteor.clean_config({"types": [dict(TYPES[0], idle=240, mineMax=1200, minInflow=1)]})
    assert error is None
    assert {k: cleaned["types"][0][k] for k in ("idle", "mineMax", "minInflow")} == \
        {"idle": 240, "mineMax": 1200, "minInflow": 1}
    assert "between" in meteor.clean_config({"types": [dict(TYPES[0], idle=5)]})[1]
    from gcm.mcp import tools

    report(client, api_headers, config={"types": TYPES})
    op = {"id": "op", "display_name": "op", "role": "operator"}
    _, is_error = tools._run("meteor_update_type", {"type": "Tiberium", "changes": {"idle": 300}}, op)
    assert not is_error
    assert report(client, api_headers, rev=1)["config"]["types"][0]["idle"] == 300
