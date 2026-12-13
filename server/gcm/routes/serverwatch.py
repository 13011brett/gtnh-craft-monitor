"""This fork: the game server's last world backup (gcm/serverwatch.py)."""

from flask import Blueprint, jsonify

from gcm import auth, serverwatch

bp = Blueprint("serverwatch", __name__)


@bp.route("/api/server/backup", methods=["GET"])
@auth.viewer_required
def server_backup_get():
    status = serverwatch.backup_status()
    return jsonify({"configured": status is not None, **(status or {})})
