from conftest import login_as

# Changing these sets should be a deliberate, reviewed decision - a route
# that serves or changes anything user-specific must never end up here.
# The base's own data: anyone may read it, unless the server is private
# (gcm.auth.is_private, test_private.py).
VIEWER_ENDPOINTS = {
    "recipe_viewer.card",
    "recipe_viewer.item",
    "recipe_viewer.listing",
    "recipe_viewer.search",
    "crafts.crafts_get",
    "crafts.crafts_history_get",
    "crafts.crafts_stats_get",  # totals over the same history
    "crafts.crafts_tree_get",  # the job tree: what the crafts list shows, arranged
    "crafts.crafts_steps_get",
    "crafts.crafts_job_get",  # one of those jobs, or its history row, for a link to it
    "power.power_get",
    "stock.stock_rules_get",
    "meteor.meteor_get", "serverwatch.server_backup_get",  # the meteor controller's status and config
    "power.power_chart_png",
    "network.network_get",
    "network.network_changes_get",
    "network.network_production_get", "network.network_production_top_get",  # made / used rates from the same history
    "network.network_info_get",  # game data about the item list's items
    "network.network_item_info_get",  # game data about one item, for craft and plan tooltips
    "network.network_history_get",
    "network.network_history_chart_png",
    "network.multiblocks_get",  # game data: the multiblocks with kits
    "network.multiblock_kit_get",  # one's kit, with the network's stock
    "network.multiblock_layout_get",  # where its blocks go, for the 3D view
    "network.multiblock_atlas_get",  # the block textures that view draws with
}
# Anyone, always: the page itself, game data icons, and signing in.
PUBLIC_ENDPOINTS = {
    "pages.favicon",  # the page's own logo, for clients that look at /favicon.ico
    "pages.icon",
    "pages.index",  # its link preview says nothing on a private server
    "pages.js_module",
    "pages.service_worker",
    "users.auth_session_get",
    "users.auth_login_post",
    "users.auth_logout_post",
    "mcp.mcp_other",  # only ever answers 405
    # OAuth for MCP clients (gcm/oauth.py): discovery documents, client
    # registration and the token endpoint, which checks its own grants.
    "oauth.protected_resource_metadata",
    "oauth.authorization_server_metadata",
    "oauth.register",
    "oauth.token",
}


def policies(flask_app):
    return {
        endpoint: getattr(view, "auth_policies", ())
        for endpoint, view in flask_app.view_functions.items()
        if endpoint != "static"
    }


def test_every_route_declares_an_auth_policy(flask_app):
    # A new route without one of the gcm.auth decorators fails here
    # instead of silently shipping unauthenticated.
    missing = sorted(e for e, p in policies(flask_app).items() if not p)
    assert missing == []


def test_public_routes_are_exactly_the_reviewed_list(flask_app):
    public = {e for e, p in policies(flask_app).items() if "public" in p}
    assert public == PUBLIC_ENDPOINTS
    viewer = {e for e, p in policies(flask_app).items() if "viewer" in p}
    assert viewer == VIEWER_ENDPOINTS


def test_api_key_routes_reject_missing_and_wrong_keys(client, api_headers):
    assert client.post("/api/crafts", json={}).status_code == 401
    assert client.post("/api/crafts", json={}, headers={"X-API-Key": "nope"}).status_code == 401
    assert client.post("/api/crafts", json={"jobs": []}, headers=api_headers).status_code == 200


def test_login_then_role_order(client):
    # login_required stacked over operator_required: anonymous is 401,
    # a signed-in viewer is 403.
    body = {"label": "Iron Ingot", "internal": "iron_ingot", "amount": 1}
    response = client.post("/api/craft/request", json=body)
    assert response.status_code == 401
    assert response.get_json() == {"error": "authentication required"}

    login_as(client, "usr_viewer", role="viewer")
    response = client.post("/api/craft/request", json=body)
    assert response.status_code == 403
    assert response.get_json() == {"error": "operator access required"}


def test_admin_routes_refuse_non_admins(client):
    assert client.get("/api/admin/users").status_code == 403
    login_as(client, "usr_operator", role="operator")
    response = client.get("/api/admin/users")
    assert response.status_code == 403
    assert response.get_json() == {"error": "administrator access required"}
    login_as(client, "usr_admin", role="admin")
    assert client.get("/api/admin/users").status_code == 200
