"""业务逻辑层：所有统计与开单都基于矩形分区，绝不逐砖展开。"""

from contextlib import contextmanager
from datetime import datetime, timezone

from .geometry import Rect, area, insert_rect, intersection, merge_rects

MAX_COORD = 4000
LAYERS = ("design", "laid")


class ServiceError(Exception):
    """可直接回给前端的业务错误（HTTP 400/409）。"""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def rect_dict(r, color=None, count=None):
    out = {"x1": r.x1, "y1": r.y1, "x2": r.x2, "y2": r.y2}
    if color is not None:
        out["color"] = color
    if count is not None:
        out["count"] = count
    return out


# ---------------------------------------------------------------- 事务与墙面

@contextmanager
def immediate(conn):
    """立即获取写锁的事务，保证并发写入串行化。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def get_wall(conn):
    return {
        "width": int(_get_meta(conn, "width", MAX_COORD)),
        "height": int(_get_meta(conn, "height", MAX_COORD)),
    }


def configure_wall(conn, width, height):
    if not (isinstance(width, int) and isinstance(height, int)):
        raise ServiceError("墙宽高必须为整数")
    if not (1 <= width <= MAX_COORD and 1 <= height <= MAX_COORD):
        raise ServiceError(f"墙宽高必须在 1..{MAX_COORD} 之间")
    # 现有色区不能落到新墙界之外
    for row in conn.execute("SELECT x2, y2 FROM cells"):
        if row["x2"] > width or row["y2"] > height:
            raise ServiceError("新墙界小于已有色区，无法缩小")
    with immediate(conn):
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('width', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(width),))
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('height', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(height),))
    return get_wall(conn)


def parse_rect(payload, wall):
    """解析并校验入参矩形（半开区间 [x1,x2)x[y1,y2)）。"""
    try:
        x1 = int(payload["x1"]); y1 = int(payload["y1"])
        x2 = int(payload["x2"]); y2 = int(payload["y2"])
    except (KeyError, TypeError, ValueError):
        raise ServiceError("x1/y1/x2/y2 必须为整数")
    color = payload.get("color")
    if not isinstance(color, str) or not color.strip():
        raise ServiceError("color 不能为空")
    color = color.strip()
    if not (0 <= x1 < x2 <= wall["width"] and 0 <= y1 < y2 <= wall["height"]):
        raise ServiceError(
            f"矩形须满足 0<=x1<x2<=墙宽、0<=y1<y2<=墙高"
            f"（当前墙 {wall['width']}x{wall['height']}）")
    return Rect(x1, y1, x2, y2), color


# ---------------------------------------------------------------- 色区读写

def _load_cells(conn, layer):
    rows = conn.execute(
        "SELECT x1,y1,x2,y2,color FROM cells WHERE layer=?", (layer,)).fetchall()
    return [(Rect(r["x1"], r["y1"], r["x2"], r["y2"]), r["color"]) for r in rows]


def _overlapping_rows(conn, layer, rect):
    """只取与改动矩形相交的分区（依赖 bbox 索引）。"""
    rows = conn.execute(
        "SELECT rowid, x1,y1,x2,y2,color FROM cells "
        "WHERE layer=? AND x1<? AND x2>? AND y1<? AND y2>?",
        (layer, rect.x2, rect.x1, rect.y2, rect.y1)).fetchall()
    return [(Rect(r["x1"], r["y1"], r["x2"], r["y2"]), r["color"], r["rowid"])
            for r in rows]


def _apply_rect(conn, layer, rect, color, source="manual", order_id=None,
                commit=True):
    """登记一个带色矩形：仅读写与它相交的色区，重叠处以本次为准。

    ``commit=False`` 时不自行开关事务，供外层事务复用。
    """
    if commit:
        conn.execute("BEGIN IMMEDIATE")
    try:
        touched = _overlapping_rows(conn, layer, rect)
        # 删除相交分区，残片与新矩形一起写回；不相交的分区完全不碰
        for _, _, rowid in touched:
            conn.execute("DELETE FROM cells WHERE rowid=?", (rowid,))
        new_cells = insert_rect([(r, c) for r, c, _ in touched], rect, color)
        conn.executemany(
            "INSERT INTO cells(layer,x1,y1,x2,y2,color) VALUES(?,?,?,?,?,?)",
            [(layer, r.x1, r.y1, r.x2, r.y2, c) for r, c in new_cells])
        conn.execute(
            "INSERT INTO rect_log(layer,x1,y1,x2,y2,color,source,order_id,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (layer, rect.x1, rect.y1, rect.x2, rect.y2, color,
             source, order_id, _now()))
    except Exception:
        if commit:
            conn.rollback()
        raise
    if commit:
        conn.commit()


def add_rect(conn, layer, payload):
    if layer not in LAYERS:
        raise ServiceError("layer 只能是 design 或 laid")
    wall = get_wall(conn)
    rect, color = parse_rect(payload, wall)
    _apply_rect(conn, layer, rect, color)
    return rect_dict(rect, color, area(rect))


def list_cells(conn, layer, region=None):
    if layer not in LAYERS:
        raise ServiceError("layer 只能是 design 或 laid")
    sql = ("SELECT x1,y1,x2,y2,color FROM cells "
           "WHERE layer=? AND x1<? AND x2>? AND y1<? AND y2>?")
    wall = get_wall(conn)
    box = region or Rect(0, 0, wall["width"], wall["height"])
    rows = conn.execute(sql, (layer, box.x2, box.x1, box.y2, box.y1)).fetchall()
    return [{"x1": r["x1"], "y1": r["y1"], "x2": r["x2"], "y2": r["y2"],
             "color": r["color"],
             "count": (r["x2"]-r["x1"])*(r["y2"]-r["y1"])} for r in rows]


def list_logs(conn, layer=None, limit=200):
    sql = ("SELECT id,layer,x1,y1,x2,y2,color,source,order_id,created_at "
           "FROM rect_log")
    params = []
    if layer in LAYERS:
        sql += " WHERE layer=?"
        params.append(layer)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


# ---------------------------------------------------------------- 错色统计

def _parse_region(payload, wall):
    if payload is None:
        return Rect(0, 0, wall["width"], wall["height"])
    try:
        x1 = int(payload["x1"]); y1 = int(payload["y1"])
        x2 = int(payload["x2"]); y2 = int(payload["y2"])
    except (KeyError, TypeError, ValueError):
        raise ServiceError("x1/y1/x2/y2 必须为整数")
    if not (0 <= x1 < x2 <= wall["width"] and 0 <= y1 < y2 <= wall["height"]):
        raise ServiceError("圈选区域超出墙界或为空")
    return Rect(x1, y1, x2, y2)


def _wrong_pieces(conn, region):
    """返回 (rect, 图样色, 实铺色, 砖数)：已铺错且图样指定了颜色的分区。

    用两套互斥分区做矩形相交，分区互不重叠，相交结果天然不重不漏；
    最后统一与圈选区域求交，保证只统计框内面积（仍无逐砖运算）。
    """
    design = _load_cells_in(conn, "design", region)
    laid = _load_cells_in(conn, "laid", region)
    pieces = []
    for drect, dcolor in design:
        for lrect, lcolor in laid:
            overlap = intersection(drect, lrect)
            if overlap is None or dcolor == lcolor:
                continue
            clipped = intersection(overlap, region)
            if clipped is not None:
                pieces.append((clipped, dcolor, lcolor, area(clipped)))
    return pieces


def _load_cells_in(conn, layer, region):
    rows = conn.execute(
        "SELECT x1,y1,x2,y2,color FROM cells "
        "WHERE layer=? AND x1<? AND x2>? AND y1<? AND y2>?",
        (layer, region.x2, region.x1, region.y2, region.y1)).fetchall()
    return [(Rect(r["x1"], r["y1"], r["x2"], r["y2"]), r["color"]) for r in rows]


def wrong_count(conn, payload=None):
    """全墙（或指定区域）错色砖数，纯矩形面积求和。"""
    wall = get_wall(conn)
    if not payload:
        region = Rect(0, 0, wall["width"], wall["height"])
    else:
        region = _parse_region(payload, wall)
    pieces = _wrong_pieces(conn, region)
    return {"wrong_count": sum(p[3] for p in pieces),
            "region": rect_dict(region),
            "wall": wall}


def wrong_rects(conn, payload=None):
    """错色分区明细，按应换色号合并相邻矩形后返回。"""
    wall = get_wall(conn)
    region = _parse_region(payload, wall) if payload else Rect(
        0, 0, wall["width"], wall["height"])
    pieces = _wrong_pieces(conn, region)
    by_color = {}
    for r, dcolor, _lcolor, _cnt in pieces:
        by_color.setdefault(dcolor, []).append(r)
    items = []
    for color, rects in by_color.items():
        for merged in merge_rects(rects):
            items.append(rect_dict(merged, color, area(merged)))
    items.sort(key=lambda it: (it["y1"], it["x1"], it["color"]))
    return {"region": rect_dict(region), "items": items,
            "wrong_count": sum(it["count"] for it in items)}


# ---------------------------------------------------------------- 返工单

def _open_order(conn):
    return conn.execute(
        "SELECT * FROM orders WHERE status='open' LIMIT 1").fetchone()


def create_order(conn, payload):
    wall = get_wall(conn)
    region = _parse_region(payload, wall)
    note = (payload or {}).get("note", "")
    note = note.strip() if isinstance(note, str) else ""
    with immediate(conn):
        if _open_order(conn) is not None:
            raise ServiceError("已有待完工返工单，请先确认完工或取消", status=409)
        pieces = _wrong_pieces(conn, region)
        if not pieces:
            raise ServiceError("圈选区域内没有已铺错且图样指定颜色的砖")
        # 快照开单时的格区与应换色号，合并同色相邻矩形
        by_color = {}
        for r, dcolor, _lcolor, _cnt in pieces:
            by_color.setdefault(dcolor, []).append(r)
        items = []
        for color, rects in by_color.items():
            for merged in merge_rects(rects):
                items.append((merged, color, area(merged)))
        items.sort(key=lambda t: (t[0].y1, t[0].x1, t[1]))
        cur = conn.execute(
            "INSERT INTO orders(status,x1,y1,x2,y2,note,created_at)"
            " VALUES('open',?,?,?,?,?,?)",
            (region.x1, region.y1, region.x2, region.y2, note, _now()))
        order_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO order_items(order_id,x1,y1,x2,y2,color,count)"
            " VALUES(?,?,?,?,?,?,?)",
            [(order_id, r.x1, r.y1, r.x2, r.y2, c, n) for r, c, n in items])
    return get_order(conn, order_id)


def list_orders(conn):
    rows = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
    out = []
    for r in rows:
        o = dict(r)
        o["total_count"] = conn.execute(
            "SELECT COALESCE(SUM(count),0) AS s FROM order_items WHERE order_id=?",
            (r["id"],)).fetchone()["s"]
        out.append(o)
    return out


def get_order(conn, order_id):
    order = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if order is None:
        raise ServiceError("返工单不存在", status=404)
    out = dict(order)
    out["items"] = [dict(r) for r in conn.execute(
        "SELECT x1,y1,x2,y2,color,count FROM order_items WHERE order_id=? "
        "ORDER BY id", (order_id,)).fetchall()]
    out["total_count"] = sum(i["count"] for i in out["items"])
    return out


def complete_order(conn, order_id):
    """确认完工：按原单的格区和颜色更新实铺。

    重复确认直接返回原单、不动实铺；重启后待完工单仍可确认（状态在 SQLite）。
    """
    order = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if order is None:
        raise ServiceError("返工单不存在", status=404)
    if order["status"] != "open":
        return get_order(conn, order_id), False  # 幂等：重复确认不改实铺
    items = conn.execute(
        "SELECT x1,y1,x2,y2,color,count FROM order_items WHERE order_id=? ORDER BY id",
        (order_id,)).fetchall()
    with immediate(conn):
        for it in items:
            rect = Rect(it["x1"], it["y1"], it["x2"], it["y2"])
            # 复用外层事务；任一色区失败则整单回滚，实铺保持原状
            _apply_rect(conn, "laid", rect, it["color"],
                        source="order", order_id=order_id, commit=False)
        conn.execute(
            "UPDATE orders SET status='done', completed_at=? WHERE id=? AND status='open'",
            (_now(), order_id))
    return get_order(conn, order_id), True
