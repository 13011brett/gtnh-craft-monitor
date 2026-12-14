"""GTNH Craft Monitor server package. create_app() is the only place
startup work happens - importing any gcm module has no side effects."""

from flask import Flask

from gcm import (
    agents, auth, backup, bottlenecks, meteor, serverwatch, charts, commands, config, db, gamedata, gamedata_check, inventory, job_tree, production, lenient_json, patterns,
    multiblocks, planner, push, recipes, retention, security, slow_requests, state, store, webhooks,
)
from gcm.routes import agent, craft_requests, crafts, mcp, network, oauth, pages, power, users
from gcm.routes import meteor as meteor_routes
from gcm.routes import serverwatch as serverwatch_routes
from gcm.routes import backup as backup_routes
from gcm.routes import gamedata as gamedata_routes
from gcm.routes import push as push_routes
from gcm.routes import stock as stock_routes
from gcm.routes import recipe_viewer as recipe_viewer_routes


def create_app(data_dir=None, api_key=None):
    """Points the app at its data directory, runs every startup step
    (schema creation/migration, restart cleanup, first-run setup, network
    snapshot reload) and returns a Flask app with every route registered.
    data_dir/api_key default to the DATA_DIR/API_KEY environment
    variables."""
    config.configure(data_dir, api_key)
    gamedata.activate()
    db.adopt_legacy_app_db()
    db.init_app_db()
    db.init_power_db()
    db.init_item_history_db()
    reload_data()
    pages.load_index_html()

    app = Flask(__name__, root_path=config.SERVER_DIR)
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
    app.json = lenient_json.LenientJSONProvider(app)
    slow_requests.init_app(app)
    security.init_app(app)
    for blueprint in (
        crafts.bp,
        craft_requests.bp,
        network.bp,
        stock_routes.bp,
        power.bp,
        users.bp,
        gamedata_routes.bp,
        recipe_viewer_routes.bp,
        push_routes.bp,
        agent.bp,
        meteor_routes.bp,
        serverwatch_routes.bp,
        backup_routes.bp,
        mcp.bp,
        oauth.bp,
        pages.bp,
    ):
        app.register_blueprint(blueprint)
    gamedata.install_configured_version()
    return app


def reload_data():
    """Reads what the server keeps in memory from the data directory: at
    startup, and again after a backup is restored over it."""
    config.load_api_key()
    store.requests.close_orphaned()
    store.users.prune_sessions()
    last_craft_id, last_cancel_id = store.requests.last_ids()
    commands.craft_requests.start_after(last_craft_id)
    commands.cancel_requests.start_after(last_cancel_id)
    auth.start_setup()
    inventory.reset()
    production.reset()
    inventory.load_snapshot()
    patterns.load_snapshot()
    charts.reset()
    # The key pair loads on first use, which may be never (gcm/push.py).
    push.reset()


def reset_runtime_state():
    """Clears every piece of in-memory state back to a fresh process.
    Used by the test suite between tests."""
    state.reset()
    auth.reset()
    commands.reset()
    agents.reset()
    meteor.reset()
    serverwatch.reset()
    charts.reset()
    gamedata.reset()
    gamedata_check.reset()
    recipes.reset()
    multiblocks.reset()
    planner.reset()
    job_tree.reset()
    bottlenecks.reset()
    inventory.reset()
    production.reset()
    backup.reset()
    retention.last_run = None
    webhooks.last_delivery = None
