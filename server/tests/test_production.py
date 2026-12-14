"""Production rates (gcm/production.py): made / used / net over a period
from recorded amounts, the Production list, meters and the watch list."""

import time

import pytest

from conftest import login_as
from gcm import production, store
from test_item_history_api import IRON, run_scan

GOLD = {"mod": "minecraft", "internal": "gold_ingot", "damage": 0, "kind": "item"}
WATER = {"mod": None, "internal": "water", "damage": None, "kind": "fluid"}


def key(item):
    return store.items.key_of(item)


def record(item, size, ago, now):
    store.items.add_rows([(key(item), "x", size, now - ago)])


class TestFlow:
    def test_rises_and_falls_are_summed_separately(self):
        rows = [(0, 100), (60, 160), (120, 130), (180, 200)]
        f = production.flow(rows, 0, 600)
        assert (f["made"], f["used"], f["net"]) == (130, 30, 100)
        assert f["seconds"] == 600
        assert f["rates"]["made"]["per_minute"] == pytest.approx(13)
        assert f["rates"]["net"]["per_second"] == pytest.approx(100 / 600)
        assert f["changes"] == 3

    def test_readings_outside_the_period_are_left_out(self):
        rows = [(0, 100), (60, 160), (700, 1000)]
        f = production.flow(rows, 30, 600)
        assert (f["made"], f["used"]) == (60, 0)

    def test_an_item_first_seen_inside_the_period_counts_from_then(self):
        f = production.flow([(300, 50), (360, 80)], 0, 600)
        assert f["from"] == 300 and f["seconds"] == 300
        assert f["made"] == 30

    def test_too_short_a_period_has_no_rates(self):
        f = production.flow([(0, 1), (10, 5)], 0, 30)
        assert f["made"] == 4 and f["rates"]["made"] is None

    def test_nothing_recorded_yet(self):
        assert production.flow([(700, 5)], 0, 600) is None

    def test_store_flows_agree_with_flow(self):
        now = time.time()
        for ago, size in ((7200, 10), (3000, 50), (2000, 20), (1000, 90)):
            record(IRON, size, ago, now)
        start = now - 3600
        made, used, first_at, changes = store.items.flows(start, now)[key(IRON)]
        f = production.flow(store.items.history(key(IRON), start), start, now)
        assert (made, used, changes) == (f["made"], f["used"], f["changes"]) == (110, 30, 3)
        assert first_at == pytest.approx(start)


class TestWindow:
    def test_named_period(self):
        start, end, period = production.window("10m", now=1000)
        assert (start, end, period) == (400, 1000, "10m")

    def test_custom_times(self):
        assert production.window(None, "100", "400", now=1000) == (100, 400, None)

    def test_custom_end_is_capped_at_now(self):
        assert production.window(None, 100, 5000, now=1000)[1] == 1000

    @pytest.mark.parametrize("args", [("year", None, None), (None, "x", None), (None, 990, None)])
    def test_bad_windows(self, args):
        with pytest.raises(ValueError):
            production.window(*args, now=1000)


class TestProductionApi:
    def test_one_item(self, client, api_headers):
        now = time.time()
        record(IRON, 100, 1800, now)
        record(IRON, 400, 1200, now)
        run_scan(client, api_headers, [dict(IRON, name="Iron Ingot", size=250)])
        body = client.get(f"/api/network/production?item={key(IRON)}&period=1h").get_json()
        p = body["production"]
        assert body["period"] == "1h" and body["meter"] is None
        assert (p["made"], p["used"], p["net"]) == (300, 150, 150)
        assert p["name"] == "Iron Ingot" and p["current"] == 250
        assert p["rates"]["made"]["per_minute"] == pytest.approx(300 / 30, rel=0.01)
        assert p["reading"] == {"watched": False, "every_seconds": None}

    def test_bad_requests(self, client):
        assert client.get("/api/network/production?item=nope").status_code == 400
        assert client.get(f"/api/network/production?item={key(IRON)}&period=year").status_code == 400

    def test_never_recorded(self, client):
        body = client.get(f"/api/network/production?item={key(GOLD)}").get_json()
        assert body["production"] is None

    def test_top_sorts_by_made_and_by_used(self, client, api_headers):
        now = time.time()
        record(IRON, 0, 1800, now)
        record(GOLD, 500, 1800, now)
        run_scan(client, api_headers, [dict(IRON, name="Iron Ingot", size=300), dict(GOLD, name="Gold Ingot", size=100)])
        made = client.get("/api/network/production/top?period=1h").get_json()
        assert [r["item"] for r in made["items"]] == [key(IRON), key(GOLD)]
        assert made["items"][0]["made"] == 300 and made["items"][0]["name"] == "Iron Ingot"
        assert made["total"] == 2 and made["meters"] == []
        used = client.get("/api/network/production/top?period=1h&sort=used").get_json()
        assert used["items"][0]["item"] == key(GOLD) and used["items"][0]["used"] == 400

    def test_top_needs_movement(self, client, api_headers):
        run_scan(client, api_headers, [dict(IRON, name="Iron Ingot", size=300)])
        assert client.get("/api/network/production/top?period=1h").get_json()["items"] == []


class TestMeters:
    def test_viewers_cannot_start_one(self, client):
        login_as(client, "v1", "viewer")
        assert client.post("/api/network/meters", json={"item": key(IRON)}).status_code == 403

    def test_start_read_and_stop(self, client, api_headers):
        login_as(client, "op", "operator")
        assert client.post("/api/network/meters", json={"item": key(IRON)}).status_code == 200
        assert client.post("/api/network/meters", json={"item": key(WATER)}).status_code == 200
        watch = client.get("/api/network/watch", headers=api_headers).get_json()
        assert {"name": "minecraft:iron_ingot", "damage": 0} in watch["items"]
        assert "water" in watch["fluids"]

        body = client.get(f"/api/network/production?item={key(IRON)}").get_json()
        assert body["meter"]["by"] == "op"
        top = client.get("/api/network/production/top").get_json()
        assert [m["item"] for m in top["meters"]] == [key(IRON), key(WATER)]
        assert top["meters"][0]["reading"]["watched"] is True

        assert client.post("/api/network/meters/stop", json={"item": key(IRON)}).status_code == 200
        assert client.post("/api/network/meters/stop", json={"item": key(IRON)}).status_code == 404
        watch = client.get("/api/network/watch", headers=api_headers).get_json()
        assert watch["items"] == []

    def test_restarting_one_keeps_a_single_meter(self):
        production.start_meter(key(IRON), now=100)
        production.start_meter(key(IRON), now=200)
        assert [(m["item"], m["started_at"]) for m in production.meters()] == [(key(IRON), 200)]

    def test_bad_key(self, client):
        login_as(client, "op", "operator")
        assert client.post("/api/network/meters", json={"item": "nope"}).status_code == 400

    def test_watch_interval_is_reported_with_a_check(self, client, api_headers):
        production.start_meter(key(IRON))
        run_scan(client, api_headers, [dict(IRON, name="Iron Ingot", size=1)])
        client.post("/api/network/levels", headers=api_headers, json={
            "checked": {"items": [{"name": "minecraft:iron_ingot", "damage": 0}], "fluids": []},
            "items": [dict(IRON, name="Iron Ingot", size=5)], "elapsed": 1, "watch_interval_seconds": 15,
        })
        body = client.get(f"/api/network/production?item={key(IRON)}&period=10m").get_json()
        assert body["production"]["reading"] == {"watched": True, "every_seconds": 15}
        assert body["production"]["made"] == 4
