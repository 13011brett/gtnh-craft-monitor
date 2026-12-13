"""The MCP tools that change something (gcm/mcp/tools.py): stock rules,
craft requests and cancels, and following a request to its outcome,
with the same role checks as the page's routes."""

import time

import pytest

from conftest import login_as
from gcm import commands, state, stock, store, tracking
from gcm.mcp import tools
from test_mcp import IRON_KEY, call, make_token, modern, ok
from test_network_api import run_scan
from test_patterns_api import PLANKS_PATTERN, item as pattern_item, run_pattern_scan
from test_stock import GOLD, IRON, cpus, scanned

GOLD_KEY = "minecraft|gold_ingot|0|item"
PLANKS_KEY = "minecraft|planks|0|item"
OPERATOR_TOOLS = {"set_stock_target", "remove_stock_target", "request_craft", "request_batch", "cancel_craft"}
# This fork's meteor controller (gcm/meteor.py): summons cost LP and a focus.
OPERATOR_TOOLS |= {"meteor_command", "meteor_update_type", "meteor_add_types"}


@pytest.fixture()
def viewer():
    return make_token("vera", role="viewer")


@pytest.fixture()
def operator():
    return make_token("olive", role="operator")


@pytest.fixture()
def network(client, api_headers):
    run_scan(client, api_headers, [[scanned(IRON, 500), scanned(GOLD, 40, craftable=False)]])
    # The game reporting: requests are refused while it's silent.
    cpus(client, api_headers, idle=2)


def tool_names(client, token):
    return {t["name"] for t in modern(client, token, "tools/list").get_json()["result"]["tools"]}


class TestRoles:
    def test_viewers_arent_offered_operators_tools(self, client, viewer, operator):
        assert not tool_names(client, viewer) & OPERATOR_TOOLS
        assert OPERATOR_TOOLS <= tool_names(client, operator)
        assert {"set_stock_alert", "remove_stock_alert", "request_status"} <= tool_names(client, viewer)

    def test_and_cant_call_them(self, client, viewer, network):
        for name, args in [
            ("request_craft", {"item": IRON_KEY, "amount": 1}),
            ("request_batch", {"items": [{"item": IRON_KEY, "amount": 1}]}),
            ("cancel_craft", {"cpu": "B0"}),
            ("set_stock_target", {"item": IRON_KEY, "keep_at_least": 1, "refill_to": 2}),
            ("remove_stock_target", {"item": IRON_KEY}),
        ]:
            answer, is_error = call(client, viewer, name, **args)
            assert is_error and "Only operators and admins" in answer, name

    def test_annotations_say_which_change_the_game(self):
        for tool in tools.TOOLS:
            hints = tool["annotations"]
            if tool["name"] in OPERATOR_TOOLS:
                assert hints["readOnlyHint"] is False and hints["destructiveHint"] is True, tool["name"]
            elif tool["name"] in ("set_stock_alert", "remove_stock_alert"):
                assert hints["readOnlyHint"] is False and hints["destructiveHint"] is False
            else:
                assert hints["readOnlyHint"] is True, tool["name"]


class TestStockRules:
    def test_alerts(self, client, viewer, network):
        saved = ok(client, viewer, "set_stock_alert", item=IRON_KEY, below=1000)
        assert saved["saved"] and saved["name"] == "Iron Ingot" and saved["now"] == 500
        assert store.stock.alerts_for_user("vera")[0]["below"] == 1000
        assert ok(client, viewer, "get_item", item=IRON_KEY)["your_low_stock_alert"] == {"below": 1000}
        assert ok(client, viewer, "remove_stock_alert", item=IRON_KEY) == {"removed": True, "item": IRON_KEY}
        assert store.stock.alerts_for_user("vera") == []
        answer, is_error = call(client, viewer, "remove_stock_alert", item=IRON_KEY)
        assert is_error and "no alert" in answer

    def test_alert_checks(self, client, viewer, network):
        assert call(client, viewer, "set_stock_alert", item=IRON_KEY, below=0)[1] is True
        answer, is_error = call(client, viewer, "set_stock_alert", item="minecraft|diamond|0|item", below=5)
        assert is_error and "isn't in the network" in answer

    def test_targets(self, client, operator, network):
        saved = ok(client, operator, "set_stock_target", item=IRON_KEY, keep_at_least=600, refill_to=900)
        assert saved["saved"] and "below that now" in saved["note"]
        target = store.stock.targets()[0]
        assert (target["key"], target["keep_at_least"], target["refill_to"]) == (IRON_KEY, 600, 900)
        assert ok(client, operator, "remove_stock_target", item=IRON_KEY)["removed"]
        assert store.stock.targets() == []
        assert call(client, operator, "remove_stock_target", item=IRON_KEY)[1] is True

    def test_infinite_amounts_are_refused_on_the_page_too(self, network):
        rule = {"label": "Iron Ingot", "mod": "minecraft", "internal": "iron_ingot", "damage": 0,
                "kind": "item", "variant": None}
        assert stock.set_target("olive", rule, 10, float("inf")) is not None
        assert stock.set_alert("olive", rule, float("inf")) is not None
        assert store.stock.targets() == []

    def test_target_checks_are_the_pages(self, client, operator, network):
        answer, is_error = call(client, operator, "set_stock_target", item=GOLD_KEY, keep_at_least=1, refill_to=2)
        assert is_error and answer == "only items the network can craft can be kept in stock"
        answer, is_error = call(client, operator, "set_stock_target", item=IRON_KEY, keep_at_least=5, refill_to=5)
        assert is_error and answer == "refill_to must be more than keep_at_least"


class TestRequestBatch:
    @pytest.fixture()
    def planks(self, client, api_headers):
        log = pattern_item("log", "Oak Wood", size=1, item_id=17)
        planks = pattern_item("planks", "Oak Wood Planks", size=2, item_id=5, isCraftable=True)
        iron = {**pattern_item("iron_ingot", "Iron Ingot", size=500, item_id=265), "isCraftable": True}
        run_scan(client, api_headers, [[log, planks, iron]], interface_terminal=True)
        run_pattern_scan(client, api_headers, [[PLANKS_PATTERN]])
        cpus(client, api_headers, idle=2)

    @pytest.fixture()
    def kit_slots(self):
        with state.crafts_lock:
            state.crafts["kit_slots"] = 1

    def test_plan_several_together(self, client, operator, planks, kit_slots):
        plan = ok(client, operator, "plan_craft", items=[{"item": PLANKS_KEY, "amount": 4}])
        assert plan["as_one_job"] is True and plan["can_craft"] is True
        [planks_row] = plan["requested"]
        # As one job, the 2 planks in stock go in too: 4 crafted from 1 log.
        assert (planks_row["name"], planks_row["crafted"], planks_row["from_storage"]) == ("Oak Wood Planks", 4, 2)
        answer, is_error = call(client, operator, "plan_craft", items=[{"item": PLANKS_KEY, "amount": 4}],
                                item=PLANKS_KEY, amount=1)
        assert is_error and "either" in answer

    def test_queued_as_one_job(self, client, operator, planks, kit_slots):
        # No pattern makes iron in this scan: missing, so forced.
        sent = ok(client, operator, "request_batch", force=True, items=[{"item": PLANKS_KEY, "amount": 4},
                                                                         {"item": IRON_KEY, "amount": 8}])
        assert "force" in sent["plan_note"]
        assert sent["queued"] and sent["as_one_job"] and sent["job_name"] == "Oak Wood Planks batch kit"
        [req] = commands.craft_requests.select(lambda r: True)
        assert req["source"] == "assistant"
        assert [i["size"] for i in req["kit_inputs"]] == [6, 508]

    def test_missing_stops_it_and_separate_queues_each(self, client, operator, planks):
        held = ok(client, operator, "request_batch", items=[{"item": PLANKS_KEY, "amount": 16}], separate=True)
        assert held["queued"] is False and [m["name"] for m in held["missing"]] == ["Oak Wood"]
        sent = ok(client, operator, "request_batch", separate=True, force=True,
                  items=[{"item": PLANKS_KEY, "amount": 4}, {"item": IRON_KEY, "amount": 8}])
        assert sent["queued"] and len(sent["request_ids"]) == 2

    def test_needs_a_kit_slot_for_one_job(self, client, operator, planks):
        answer, is_error = call(client, operator, "request_batch", items=[{"item": PLANKS_KEY, "amount": 1}])
        assert is_error and "separate=true" in answer
        answer, is_error = call(client, operator, "request_batch", items=[{"item": "nope", "amount": 1}])
        assert is_error and answer.startswith("items:")


class TestRequestCraft:
    def test_without_patterns_it_is_sent_unchecked(self, client, operator, network, api_headers):
        sent = ok(client, operator, "request_craft", item=IRON_KEY, amount=64)
        assert sent["queued"] and sent["name"] == "Iron Ingot" and sent["amount"] == 64
        assert sent["unit"] == "items" and sent["in_stock"] == 500
        assert "Couldn't check the ingredients" in sent["plan_note"]
        pending = client.get("/api/craft/requests/pending", headers=api_headers).get_json()["requests"]
        assert [(r["id"], r["label"], r["amount"], r["user_id"]) for r in pending] == [
            (sent["request_id"], "Iron Ingot", 64, "olive")
        ]

    def test_missing_ingredients_stop_it_unless_forced(self, client, operator, api_headers):
        log = pattern_item("log", "Oak Wood", size=1, item_id=17)
        planks = pattern_item("planks", "Oak Wood Planks", size=0, item_id=5, isCraftable=True)
        run_scan(client, api_headers, [[log, planks]], interface_terminal=True)
        run_pattern_scan(client, api_headers, [[PLANKS_PATTERN]])
        cpus(client, api_headers, idle=2)

        held = ok(client, operator, "request_craft", item=PLANKS_KEY, amount=16)
        assert held["queued"] is False
        assert [(m["name"], m["missing"]) for m in held["missing"]] == [("Oak Wood", 3)]
        assert commands.craft_requests.select(lambda r: True) == []

        assert ok(client, operator, "request_craft", item=PLANKS_KEY, amount=4)["queued"] is True
        forced = ok(client, operator, "request_craft", item=PLANKS_KEY, amount=16, force=True,
                    allow_duplicate=True)
        assert forced["queued"] and "force" in forced["plan_note"]

    def test_only_craftable_items(self, client, operator, network):
        answer, is_error = call(client, operator, "request_craft", item=GOLD_KEY, amount=1)
        assert is_error and "no pattern" in answer
        assert call(client, operator, "request_craft", item=IRON_KEY, amount=0)[1] is True

    def test_status_follows_it_to_the_end(self, client, operator, viewer, network, api_headers):
        req_id = ok(client, operator, "request_craft", item=IRON_KEY, amount=8)["request_id"]
        assert ok(client, operator, "request_status", request_id=req_id)["status"] == "pending"
        client.get("/api/craft/requests/pending", headers=api_headers)
        client.post(f"/api/craft/requests/{req_id}/result", json={"status": "accepted", "cpu_name": "B0"},
                    headers=api_headers)
        done = ok(client, operator, "request_status", request_id=req_id)
        assert (done["status"], done["cpu"]) == ("accepted", "B0")
        # Someone else's request isn't yours to look at.
        assert call(client, viewer, "request_status", request_id=req_id)[1] is True

    def test_one_the_game_never_picks_up_ends_up_failed(self, client, operator, network, monkeypatch):
        # Nothing else looks at the queue (no game, no page open): asking
        # for the status still expires it.
        req_id = ok(client, operator, "request_craft", item=IRON_KEY, amount=8)["request_id"]
        real_time = time.time
        monkeypatch.setattr(time, "time", lambda: real_time() + commands.craft_requests.pickup_timeout + 1)
        status = ok(client, operator, "request_status", request_id=req_id)
        assert status["status"] == "failed" and "didn't pick up" in status["reason"]

    def test_a_failed_request_says_why(self, client, operator, network, api_headers):
        req_id = ok(client, operator, "request_craft", item=IRON_KEY, amount=8)["request_id"]
        client.get("/api/craft/requests/pending", headers=api_headers)
        client.post(f"/api/craft/requests/{req_id}/result",
                    json={"status": "failed", "reason": "missing Iron Ore"}, headers=api_headers)
        failed = ok(client, operator, "request_status", request_id=req_id)
        assert (failed["status"], failed["reason"]) == ("failed", "missing Iron Ore")


class TestCancelCraft:
    def test_cancels_the_job_current_crafts_showed(self, client, operator, api_headers):
        cpus(client, api_headers, idle=1, busy=[IRON])
        job = ok(client, operator, "current_crafts")["busy_cpus"][0]
        assert job["job_id"] == "minecraft|iron_ingot|0"
        sent = ok(client, operator, "cancel_craft", cpu="B0", job_id=job["job_id"])
        assert sent["queued"]
        status = ok(client, operator, "request_status", request_id=sent["request_id"], type="cancel")
        assert status["status"] == "pending" and status["making"] == "Iron Ingot"
        client.get("/api/craft/cancel/pending", headers=api_headers)
        client.post(f"/api/craft/cancel/{sent['request_id']}/result", json={"success": True}, headers=api_headers)
        status = ok(client, operator, "request_status", request_id=sent["request_id"], type="cancel")
        assert status["status"] == "cancelled"

    def test_not_when_the_cpu_moved_on(self, client, operator, api_headers):
        cpus(client, api_headers, idle=1, busy=[GOLD])
        answer, is_error = call(client, operator, "cancel_craft", cpu="B0", job_id="minecraft|iron_ingot|0")
        assert is_error and "different job" in answer
        assert commands.cancel_requests.select(lambda r: True) == []

    def test_job_id_is_required_when_the_cpu_says_what_it_makes(self, client, operator, api_headers):
        cpus(client, api_headers, idle=0, busy=[IRON])
        answer, is_error = call(client, operator, "cancel_craft", cpu="B0")
        assert is_error and "job_id" in answer
        assert commands.cancel_requests.select(lambda r: True) == []

    def test_but_not_for_a_cpu_without_a_crafting_monitor(self, client, operator, api_headers):
        client.post("/api/crafts", json={"source": "me", "jobs": [{"name": "M1", "busy": True}]},
                    headers=api_headers)
        assert ok(client, operator, "current_crafts")["busy_cpus"][0]["job_id"] is None
        assert ok(client, operator, "cancel_craft", cpu="M1")["queued"] is True

    def test_not_an_idle_or_unknown_cpu(self, client, operator, api_headers):
        cpus(client, api_headers, idle=1)
        assert "not currently busy" in call(client, operator, "cancel_craft", cpu="I0")[0]
        assert "unknown" in call(client, operator, "cancel_craft", cpu="Z9")[0]
        assert call(client, operator, "cancel_craft", cpu="I0", job_id="nonsense")[1] is True


class TestGuardrails:
    def test_no_second_craft_while_one_is_waiting(self, client, operator, network):
        first = ok(client, operator, "request_craft", item=IRON_KEY, amount=8)
        assert first["queued"]
        again = ok(client, operator, "request_craft", item=IRON_KEY, amount=8)
        assert again["queued"] is False
        assert again["already"] == ["a request for 8 is waiting for the game"]
        assert ok(client, operator, "request_craft", item=IRON_KEY, amount=8, allow_duplicate=True)["queued"]

    def test_nor_while_a_cpu_makes_it(self, client, operator, api_headers, network):
        cpus(client, api_headers, idle=1, busy=[IRON])
        held = ok(client, operator, "request_craft", item=IRON_KEY, amount=8)
        assert held["queued"] is False and held["already"][0].startswith("a crafting CPU is making it now")

    def test_nor_while_its_target_refills_it(self, client, operator, network, monkeypatch):
        monkeypatch.setattr(stock, "pending_auto_requests", lambda: {IRON_KEY: {}})
        held = ok(client, operator, "request_craft", item=IRON_KEY, amount=8)
        assert held["already"] == ["its keep-in-stock target has asked for a refill"]

    def test_refused_while_the_game_is_silent(self, client, operator, api_headers, monkeypatch):
        run_scan(client, api_headers, [[scanned(IRON, 500)]])
        answer, is_error = call(client, operator, "request_craft", item=IRON_KEY, amount=8)
        assert is_error and "hasn't reported since the server started" in answer
        cpus(client, api_headers, idle=1, busy=[GOLD])
        real_time = time.time
        monkeypatch.setattr(time, "time", lambda: real_time() + 600)
        answer, is_error = call(client, operator, "request_craft", item=IRON_KEY, amount=8)
        assert is_error and "hasn't reported for 10 min" in answer
        answer, is_error = call(client, operator, "cancel_craft", cpu="B0", job_id="minecraft|gold_ingot|0")
        assert is_error and "expire unanswered" in answer
        assert commands.craft_requests.select(lambda r: True) == []


class TestAttribution:
    def test_current_crafts_says_who_started_each_job(self, client, operator, network, api_headers):
        req_id = ok(client, operator, "request_craft", item=IRON_KEY, amount=8)["request_id"]
        client.get("/api/craft/requests/pending", headers=api_headers)
        client.post(f"/api/craft/requests/{req_id}/result", json={"status": "accepted", "cpu_name": "I0"},
                    headers=api_headers)
        tracking.start_requested_job("olive", "I1", "Gold Ingot", None, time.time(), auto=True)
        jobs = [
            {"name": "I0", "busy": True, "final_output": "Iron Ingot", "final_output_mod": "minecraft",
             "final_output_internal": "iron_ingot", "final_output_damage": 0},
            {"name": "I1", "busy": True, "final_output": "Gold Ingot", "final_output_mod": "minecraft",
             "final_output_internal": "gold_ingot", "final_output_damage": 0},
            {"name": "X9", "busy": True, "final_output": "Stone", "final_output_mod": "minecraft",
             "final_output_internal": "stone", "final_output_damage": 0},
        ]
        client.post("/api/crafts", json={"source": "me", "jobs": jobs}, headers=api_headers)
        started = {c["cpu"]: c["started_by"] for c in ok(client, operator, "current_crafts")["busy_cpus"]}
        assert started == {"I0": "olive", "I1": "a keep-in-stock target", "X9": None}
        # Not on what the (possibly public) page gets.
        assert all("requested_by" not in j for j in client.get("/api/crafts").get_json()["jobs"])

    def test_history_says_the_assistant_did_it(self, client, operator, network, api_headers):
        ok(client, operator, "request_craft", item=IRON_KEY, amount=8)
        cpus(client, api_headers, idle=0, busy=[GOLD])
        ok(client, operator, "cancel_craft", cpu="B0", job_id="minecraft|gold_ingot|0")
        login_as(client, "ada", role="admin")
        client.post("/api/craft/request", json={"label": "Gold Ingot", "mod": "minecraft",
                                                "internal": "gold_ingot", "damage": 0, "amount": 1})
        events = client.get("/api/admin/users/olive/history").get_json()["events"]
        assert sorted((e["type"], e["source"]) for e in events) == [("cancel", "assistant"), ("request", "assistant")]
        assert client.get("/api/admin/users/ada/history").get_json()["events"][0]["source"] == "manual"
