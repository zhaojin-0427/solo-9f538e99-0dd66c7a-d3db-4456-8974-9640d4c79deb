"""HTTP 路由层。"""

from flask import Blueprint, jsonify, render_template, request

from . import services
from .db import get_db

bp = Blueprint("api", __name__)


def _json():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@bp.app_errorhandler(services.ServiceError)
def handle_service_error(err):
    return jsonify({"error": str(err)}), err.status


@bp.get("/")
def index():
    return render_template("index.html")


@bp.get("/api/health")
def health():
    return jsonify({"ok": True})


# ---------------------------------------------------------------- 墙面

@bp.get("/api/wall")
def wall_info():
    return jsonify(services.get_wall(get_db()))


@bp.put("/api/wall")
def wall_configure():
    data = _json()
    return jsonify(services.configure_wall(
        get_db(), data.get("width"), data.get("height")))


# ---------------------------------------------------------------- 改稿 / 记工

@bp.post("/api/rects/<layer>")
def add_rect(layer):
    return jsonify(services.add_rect(get_db(), layer, _json()))


@bp.get("/api/rects/<layer>")
def list_rects(layer):
    return jsonify(services.list_cells(get_db(), layer))


@bp.get("/api/logs")
def list_logs():
    layer = request.args.get("layer")
    return jsonify(services.list_logs(get_db(), layer=layer))


# ---------------------------------------------------------------- 统计 / 圈选

@bp.post("/api/wrong/count")
def wrong_count():
    return jsonify(services.wrong_count(get_db(), _json()))


@bp.get("/api/wrong/count")
def wrong_count_get():
    args = request.args
    if not args:
        payload = None
    else:
        payload = {k: int(args[k]) for k in ("x1", "y1", "x2", "y2") if k in args}
    return jsonify(services.wrong_count(get_db(), payload))


@bp.post("/api/wrong/rects")
def wrong_rects():
    return jsonify(services.wrong_rects(get_db(), _json()))


# ---------------------------------------------------------------- 返工单

@bp.post("/api/orders")
def create_order():
    return jsonify(services.create_order(get_db(), _json())), 201


@bp.get("/api/orders")
def list_orders():
    return jsonify(services.list_orders(get_db()))


@bp.get("/api/orders/<int:order_id>")
def get_order(order_id):
    return jsonify(services.get_order(get_db(), order_id))


@bp.post("/api/orders/<int:order_id>/complete")
def complete_order(order_id):
    order, changed = services.complete_order(get_db(), order_id)
    return jsonify({"order": order, "applied": changed})
