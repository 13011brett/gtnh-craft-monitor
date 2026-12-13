"""The Meteors tab (gcm/meteor.py): meteor.lua's reports, the meteor
config the site keeps for it, and commands for it. Changing the config
or queueing a command summons real meteors, so both are for operators."""

from flask import Blueprint, g, jsonify

from gcm import auth, meteor, request_body

bp = Blueprint("meteor", __name__)


@bp.route("/api/meteor/report", methods=["POST"])
@auth.api_key_required
def meteor_report():
    return jsonify(meteor.report(request_body.json_object()))


@bp.route("/api/meteor", methods=["GET"])
@auth.viewer_required
def meteor_get():
    return jsonify(meteor.snapshot())


@bp.route("/api/meteor/config", methods=["PUT"])
@auth.login_required
@auth.operator_required
def meteor_config_put():
    """Body: {"config": {types, settings, bus}, "base_rev": n}."""
    payload = request_body.json_object()
    entry, error = meteor.save_config(payload.get("config"), g.user["display_name"], payload.get("base_rev"))
    if error:
        return jsonify({"error": error}), 400
    return jsonify(entry)


@bp.route("/api/meteor/command", methods=["POST"])
@auth.login_required
@auth.operator_required
def meteor_command():
    """Body: {"action": ..., "type": name for summon}."""
    payload = request_body.json_object()
    cmd_id, error = meteor.queue(payload.get("action"), payload.get("type"), g.user["display_name"])
    if error:
        return jsonify({"error": error}), 400
    return jsonify({"id": cmd_id})
