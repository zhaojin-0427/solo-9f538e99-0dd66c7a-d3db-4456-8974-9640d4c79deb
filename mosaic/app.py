"""Mosaic rework tracker.

Walls are made of up to 4000 x 4000 bricks.  Both the design and the as-built
lay are stored as integer rectangles ("colour regions").  Rectangles in the
same layer may overlap; the region recorded later wins.  All statistics and
order generation work on the resulting disjoint rectangles, never on
individual bricks, so a 16-million-brick wall stays cheap to query.
"""

import heapq
import json
import os
import sqlite3
from datetime import datetime, timezone

from flask import Flask, g, jsonify, render_template, request

MIN_WALL = 1
MAX_WALL = 4000
MIN_COLOUR = 0
MAX_COLOUR = 1000000

SCHEMA = """
CREATE TABLE IF NOT EXISTS wall (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    width INTEGER NOT NULL CHECK (width BETWEEN 1 AND 4000),
    height INTEGER NOT NULL CHECK (height BETWEEN 1 AND 4000)
);

CREATE TABLE IF NOT EXISTS revision (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wall_id INTEGER NOT NULL REFERENCES wall(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('design', 'built')),
    revision_no INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (wall_id, kind, revision_no)
);

CREATE TABLE IF NOT EXISTS region (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wall_id INTEGER NOT NULL REFERENCES wall(id) ON DELETE CASCADE,
    layer TEXT NOT NULL CHECK (layer IN ('design', 'built')),
    revision_id INTEGER NOT NULL,       -- revision_no within (wall, layer)
    colour INTEGER,                     -- NULL means "no colour specified"
    x0 INTEGER NOT NULL,
    y0 INTEGER NOT NULL,
    x1 INTEGER NOT NULL,                -- inclusive
    y1 INTEGER NOT NULL,                -- inclusive
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS region_lookup
    ON region(wall_id, layer, revision_id);
CREATE INDEX IF NOT EXISTS region_bbox
    ON region(wall_id, layer, x0, x1, y0, y1);

CREATE TABLE IF NOT EXISTS order_ (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wall_id INTEGER NOT NULL REFERENCES wall(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN ('open', 'done')),
    x0 INTEGER NOT NULL,
    y0 INTEGER NOT NULL,
    x1 INTEGER NOT NULL,
    y1 INTEGER NOT NULL,
    design_revision INTEGER NOT NULL,
    built_revision INTEGER NOT NULL,
    items TEXT NOT NULL,                -- JSON snapshot of the order lines
    tiles INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    confirmed_at TEXT
);

-- At most one open (awaiting completion) order per wall.
CREATE UNIQUE INDEX IF NOT EXISTS one_open_order_per_wall
    ON order_(wall_id) WHERE status = 'open';
"""


def sq_rect(ax0, ay0, ax1, ay1, bx0, by0, bx1, by1):
    """Intersection of two inclusive rectangles, or None."""
    x0 = max(ax0, bx0)
    y0 = max(ay0, by0)
    x1 = min(ax1, bx1)
    y1 = min(ay1, by1)
    if x0 > x1 or y0 > y1:
        return None
    return (x0, y0, x1, y1)


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _paint(rects, clip):
    """Resolve overlapping rectangles in "later wins" order.

    `rects` are (x0, y0, x1, y1, colour, priority) with priority increasing in
    recording order.  `clip` is an optional inclusive window.

    Returns disjoint cells (x0, y0, x1, y1, colour).  Work is proportional to
    the number of rectangles and their coordinate boundaries, never to the
    number of bricks.
    """
    prepared = []
    for x0, y0, x1, y1, colour, prio in rects:
        if clip is not None:
            hit = sq_rect(x0, y0, x1, y1, *clip)
            if hit is None:
                continue
            x0, y0, x1, y1 = hit
        prepared.append((x0, y0, x1, y1, colour, prio))
    if not prepared:
        return []

    starts = {}
    ends = {}
    for idx, rect in enumerate(prepared):
        starts.setdefault(rect[0], []).append(idx)
        ends.setdefault(rect[2] + 1, []).append(idx)
    xs = sorted(set(starts) | set(ends))

    cells = []
    active = set()
    for i in range(len(xs) - 1):
        x = xs[i]
        xe = xs[i + 1] - 1
        for idx in ends.get(x, ()):
            active.discard(idx)
        for idx in starts.get(x, ()):
            active.add(idx)
        if not active or xe < x:
            continue

        ys = sorted(
            {prepared[idx][1] for idx in active}
            | {prepared[idx][3] + 1 for idx in active}
        )
        y_starts = {}
        for idx in active:
            y_starts.setdefault(prepared[idx][1], []).append(idx)
        # Lazily ordered by descending priority (later recordings first).
        prio_heap = []

        for j in range(len(ys) - 1):
            y = ys[j]
            ny = ys[j + 1] - 1
            for idx in y_starts.get(y, ()):
                r = prepared[idx]
                heapq.heappush(
                    prio_heap, (tuple(-v for v in r[5]), r[3], r[4])
                )
            # Vertical slices are closed at y0; drop rectangles that ended.
            while prio_heap and prio_heap[0][1] < y:
                heapq.heappop(prio_heap)
            if not prio_heap:
                continue
            colour = prio_heap[0][2]
            if colour is None:
                continue
            # Coalesce with the cell directly below when the x span matches.
            last = cells[-1] if cells else None
            if (last is not None and last[4] == colour
                    and last[0] == x and last[2] == xe
                    and last[3] + 1 == y):
                cells[-1] = (last[0], last[1], last[2], ny, colour)
            else:
                cells.append((x, y, xe, ny, colour))
    return cells


def merge_cells(cells):
    """Merge adjacent same-colour cells into at most one rectangle per band.

    The sweep tiling cuts every cell at its neighbours' boundaries, so one
    pass is not enough: strips become mergeable only after ragged neighbours
    have been consolidated.  Vertical then horizontal passes are repeated
    until the cell count stops dropping, which converges quickly for grid
    tilings while keeping the lines compact.
    """
    if not cells:
        return []
    work = [tuple(c) for c in cells]
    while True:
        before = len(work)

        # Merge cells with the same colour and x-span that are adjacent in y.
        out = []
        current = {}
        for cell in sorted(work, key=lambda c: (c[4], c[0], c[2], c[1])):
            key = (cell[4], cell[0], cell[2])
            last = current.get(key)
            if last is not None and last[3] + 1 == cell[1]:
                last[3] = cell[3]
            else:
                fresh = list(cell)
                current[key] = fresh
                out.append(fresh)
        work = [tuple(c) for c in out]

        # Merge cells with the same colour and y-span that are adjacent in x.
        out = []
        current = {}
        for cell in sorted(work, key=lambda c: (c[4], c[1], c[3], c[0])):
            key = (cell[4], cell[1], cell[3])
            last = current.get(key)
            if last is not None and last[2] + 1 == cell[0]:
                last[2] = cell[2]
            else:
                fresh = list(cell)
                current[key] = fresh
                out.append(fresh)
        work = [tuple(c) for c in out]

        if len(work) == before:
            return work


def compare_cells(design_cells, built_cells):
    """Intersect two disjoint tilings.

    Returns (wrong, unpainted, design_bricks, by_colour) where:
      wrong          : list of (x0, y0, x1, y1, design_colour) bricks whose
                       as-built colour exists and differs from the design;
      unpainted      : number of designed bricks with no as-built colour;
      design_bricks  : number of bricks for which the design fixes a colour;
      by_colour      : dict design colour -> wrong brick count.
    """
    dstarts, dends = {}, {}
    for idx, c in enumerate(design_cells):
        dstarts.setdefault(c[0], []).append(idx)
        dends.setdefault(c[2] + 1, []).append(idx)
    bstarts, bends = {}, {}
    for idx, c in enumerate(built_cells):
        bstarts.setdefault(c[0], []).append(idx)
        bends.setdefault(c[2] + 1, []).append(idx)
    xs = sorted(
        set(dstarts) | set(dends) | set(bstarts) | set(bends)
    )

    wrong = []
    unpainted = 0
    design_bricks = 0
    by_colour = {}
    dactive, bactive = set(), set()
    for i in range(len(xs) - 1):
        x = xs[i]
        xe = xs[i + 1] - 1
        for idx in dends.get(x, ()):
            dactive.discard(idx)
        for idx in dstarts.get(x, ()):
            dactive.add(idx)
        for idx in bends.get(x, ()):
            bactive.discard(idx)
        for idx in bstarts.get(x, ()):
            bactive.add(idx)
        if not dactive or xe < x:
            continue
        # Design cells are disjoint; order them by y start so a single
        # advancing pointer finds the cell covering each y band.
        dordered = sorted(dactive, key=lambda i: design_cells[i][1])
        bordered = sorted(bactive, key=lambda i: built_cells[i][1])
        ys = sorted(
            {design_cells[i][1] for i in dactive}
            | {design_cells[i][3] + 1 for i in dactive}
            | {built_cells[i][1] for i in bactive}
            | {built_cells[i][3] + 1 for i in bactive}
        )
        di = bi = 0
        for j in range(len(ys) - 1):
            y = ys[j]
            ny = ys[j + 1] - 1
            while di < len(dordered) and design_cells[dordered[di]][3] < y:
                di += 1
            dcol = None
            if di < len(dordered):
                c = design_cells[dordered[di]]
                if c[1] <= y:
                    dcol = c[4]
            if dcol is None:
                continue
            while bi < len(bordered) and built_cells[bordered[bi]][3] < y:
                bi += 1
            bcol = None
            if bi < len(bordered):
                c = built_cells[bordered[bi]]
                if c[1] <= y:
                    bcol = c[4]
            count = (xe - x + 1) * (ny - y + 1)
            design_bricks += count
            if bcol is None:
                # Nothing laid (or laid without a colour): not a wrong colour.
                unpainted += count
            elif bcol != dcol:
                wrong.append((x, y, xe, ny, dcol))
                by_colour[dcol] = by_colour.get(dcol, 0) + count
    return wrong, unpainted, design_bricks, by_colour


def create_app(db_path=None):
    app = Flask(__name__)
    app.config["DB_PATH"] = db_path or os.environ.get(
        "MOSAIC_DB", os.path.join(app.instance_path, "mosaic.sqlite3")
    )
    app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
    db_dir = os.path.dirname(os.path.abspath(app.config["DB_PATH"]))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)

    class ApiError(Exception):
        def __init__(self, message, status=400):
            super().__init__(message)
            self.status = status

    def fail(message, status=400):
        raise ApiError(message, status)

    @app.errorhandler(ApiError)
    def handle_api_error(err):
        return jsonify(ok=False, error=str(err)), getattr(err, "status", 400)

    @app.errorhandler(404)
    def handle_404(err):
        return jsonify(ok=False, error="not found"), 404

    def get_db():
        if "db" not in g:
            conn = sqlite3.connect(
                app.config["DB_PATH"], timeout=30, isolation_level=None
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
            g.db = conn
        return g.db

    app.get_db = get_db

    @app.teardown_appcontext
    def close_db(exc):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    def init_db():
        conn = sqlite3.connect(app.config["DB_PATH"], timeout=30)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()

    app.init_db = init_db
    init_db()

    # ------------------------------------------------------------- validation

    def payload():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            fail("request body must be a JSON object")
        return data

    def int_field(obj, name, lo=None, hi=None):
        if name not in obj:
            fail(f"missing field: {name}")
        val = obj[name]
        if isinstance(val, bool) or not isinstance(val, int):
            fail(f"{name} must be an integer")
        if lo is not None and val < lo:
            fail(f"{name} must be >= {lo}")
        if hi is not None and val > hi:
            fail(f"{name} must be <= {hi}")
        return val

    def colour_field(obj):
        if "colour" not in obj:
            fail("missing field: colour")
        colour = obj["colour"]
        if colour is None:
            return None
        if isinstance(colour, bool) or not isinstance(colour, int):
            fail("colour must be an integer or null")
        if not (MIN_COLOUR <= colour <= MAX_COLOUR):
            fail(f"colour must be between {MIN_COLOUR} and {MAX_COLOUR}")
        return colour

    def rect_fields(obj):
        x0 = int_field(obj, "x0", 0)
        y0 = int_field(obj, "y0", 0)
        x1 = int_field(obj, "x1", 0)
        y1 = int_field(obj, "y1", 0)
        if x1 < x0 or y1 < y0:
            fail("rectangle end must not precede start")
        return x0, y0, x1, y1

    def parse_rect(obj):
        if not isinstance(obj, dict):
            fail("each region must be an object")
        return (colour_field(obj),) + rect_fields(obj)

    def check_in_wall(rect, wall):
        _, x0, y0, x1, y1 = rect
        if x1 >= wall["width"] or y1 >= wall["height"]:
            fail("rectangle lies outside the wall")

    def parse_window(obj, wall):
        if isinstance(obj.get("window"), dict):
            obj = obj["window"]
        x0, y0, x1, y1 = rect_fields(obj)
        if x1 >= wall["width"] or y1 >= wall["height"]:
            fail("window lies outside the wall")
        return (x0, y0, x1, y1)

    # ---------------------------------------------------------------- storage

    def get_wall(db, wall_id):
        row = db.execute("SELECT * FROM wall WHERE id=?", (wall_id,)).fetchone()
        if row is None:
            fail("wall not found", 404)
        return row

    def current_revision(db, wall_id, layer):
        row = db.execute(
            "SELECT MAX(revision_no) AS n FROM revision WHERE wall_id=? AND kind=?",
            (wall_id, layer),
        ).fetchone()
        return row["n"] or 0

    def layer_cells(db, wall_id, layer, revision, window=None):
        """Resolve one layer up to `revision`, clipped to `window`.

        Only regions whose bounding box intersects the window are read."""
        sql = (
            "SELECT * FROM region WHERE wall_id=? AND layer=? AND revision_id<=? "
        )
        args = [wall_id, layer, revision]
        if window is not None:
            sql += "AND x1>=? AND x0<=? AND y1>=? AND y0<=? "
            args += [window[0], window[2], window[1], window[3]]
        sql += "ORDER BY revision_id, id"
        rows = db.execute(sql, args).fetchall()
        rects = [
            (r["x0"], r["y0"], r["x1"], r["y1"], r["colour"],
             (r["revision_id"], r["id"]))
            for r in rows
        ]
        return _paint(rects, window)

    def analyse(db, wall_id, window, design_rev=None, built_rev=None):
        if design_rev is None:
            design_rev = current_revision(db, wall_id, "design")
        if built_rev is None:
            built_rev = current_revision(db, wall_id, "built")
        dcells = layer_cells(db, wall_id, "design", design_rev, window)
        bcells = layer_cells(db, wall_id, "built", built_rev, window)
        wrong, unpainted, design_bricks, by_colour = compare_cells(dcells, bcells)
        return {
            "wrong_cells": wrong,
            "unpainted": unpainted,
            "design_bricks": design_bricks,
            "by_colour": by_colour,
            "design_revision": design_rev,
            "built_revision": built_rev,
        }

    def full_window(wall):
        return (0, 0, wall["width"] - 1, wall["height"] - 1)

    def order_items(wrong_cells):
        merged = merge_cells(wrong_cells)
        items = []
        for x0, y0, x1, y1, colour in merged:
            items.append({
                "colour": colour,
                "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                "bricks": (x1 - x0 + 1) * (y1 - y0 + 1),
            })
        items.sort(key=lambda it: (it["colour"], it["y0"], it["x0"]))
        return items

    def order_dict(row):
        d = dict(row)
        d["items"] = json.loads(d["items"])
        d["by_colour"] = {}
        for it in d["items"]:
            d["by_colour"][str(it["colour"])] = (
                d["by_colour"].get(str(it["colour"]), 0) + it["bricks"]
            )
        return d

    def load_order(db, order_id):
        row = db.execute("SELECT * FROM order_ WHERE id=?", (order_id,)).fetchone()
        if row is None:
            fail("order not found", 404)
        return row

    # -------------------------------------------------------------- page/API

    @app.get("/")
    def index():
        return render_template("index.html", max_wall=MAX_WALL,
                               max_colour=MAX_COLOUR)

    @app.get("/api/walls")
    def list_walls():
        db = get_db()
        rows = db.execute("SELECT * FROM wall ORDER BY id").fetchall()
        return jsonify(ok=True, walls=[dict(r) for r in rows])

    @app.post("/api/walls")
    def create_wall():
        body = payload()
        width = int_field(body, "width", MIN_WALL, MAX_WALL)
        height = int_field(body, "height", MIN_WALL, MAX_WALL)
        name = body.get("name", "")
        if not isinstance(name, str):
            fail("name must be a string")
        db = get_db()
        cur = db.execute(
            "INSERT INTO wall (name, width, height) VALUES (?,?,?)",
            (name.strip(), width, height),
        )
        db.commit()
        return jsonify(ok=True, wall={"id": cur.lastrowid, "name": name.strip(),
                                      "width": width, "height": height}), 201

    @app.get("/api/walls/<int:wall_id>")
    def wall_detail(wall_id):
        db = get_db()
        wall = get_wall(db, wall_id)
        counts = {
            layer: db.execute(
                "SELECT COUNT(*) AS n FROM region WHERE wall_id=? AND layer=?",
                (wall_id, layer),
            ).fetchone()["n"]
            for layer in ("design", "built")
        }
        open_row = db.execute(
            "SELECT id FROM order_ WHERE wall_id=? AND status='open'", (wall_id,)
        ).fetchone()
        return jsonify(
            ok=True,
            wall=dict(wall),
            regions=counts,
            design_revision=current_revision(db, wall_id, "design"),
            built_revision=current_revision(db, wall_id, "built"),
            open_order_id=open_row["id"] if open_row else None,
        )

    def window_from_query(wall):
        if not request.args:
            return full_window(wall)
        try:
            window = tuple(
                int(request.args[k]) for k in ("x0", "y0", "x1", "y1")
            )
        except (KeyError, ValueError):
            fail("window requires integer x0, y0, x1, y1")
        if window[2] < window[0] or window[3] < window[1]:
            fail("window end must not precede start")
        if (window[0] < 0 or window[1] < 0
                or window[2] >= wall["width"] or window[3] >= wall["height"]):
            fail("window lies outside the wall")
        return window

    @app.get("/api/walls/<int:wall_id>/stats")
    def wall_stats(wall_id):
        db = get_db()
        wall = get_wall(db, wall_id)
        window = window_from_query(wall)
        result = analyse(db, wall_id, window)
        return jsonify(
            ok=True,
            window=window,
            wrong_bricks=sum(result["by_colour"].values()),
            unpainted_bricks=result["unpainted"],
            design_bricks=result["design_bricks"],
            design_revision=result["design_revision"],
            built_revision=result["built_revision"],
            by_colour=[
                {"colour": c, "bricks": n}
                for c, n in sorted(result["by_colour"].items())
            ],
        )

    @app.post("/api/walls/<int:wall_id>/regions")
    def add_regions(wall_id):
        """Record a batch of rectangles for one layer.

        Only the new rectangles are written; nothing else is rewritten."""
        body = payload()
        db = get_db()
        wall = get_wall(db, wall_id)
        layer = body.get("layer")
        if layer == "as-built":
            layer = "built"
        if layer == "drawing":
            layer = "design"
        if layer not in ("design", "built"):
            fail("layer must be 'design' or 'built'")
        rects = body.get("regions")
        if not isinstance(rects, list) or not rects:
            fail("regions must be a non-empty list")
        if len(rects) > 50000:
            fail("too many regions in one request")
        parsed = [parse_rect(r) for r in rects]
        for rect in parsed:
            check_in_wall(rect, wall)
        db.execute("BEGIN IMMEDIATE")
        try:
            rev = current_revision(db, wall_id, layer) + 1
            db.execute(
                "INSERT INTO revision (wall_id, kind, revision_no, created_at) "
                "VALUES (?,?,?,?)",
                (wall_id, layer, rev, now_iso()),
            )
            stamp = now_iso()
            db.executemany(
                "INSERT INTO region (wall_id, layer, revision_id, colour, "
                "x0, y0, x1, y1, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                [(wall_id, layer, rev, colour, x0, y0, x1, y1, stamp)
                 for colour, x0, y0, x1, y1 in parsed],
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
        return jsonify(ok=True, layer=layer, revision=rev,
                       recorded=len(parsed)), 201

    @app.get("/api/walls/<int:wall_id>/regions")
    def list_regions(wall_id):
        db = get_db()
        get_wall(db, wall_id)
        layer = request.args.get("layer")
        if layer == "as-built":
            layer = "built"
        if layer not in ("design", "built"):
            fail("layer must be 'design' or 'built'")
        rows = db.execute(
            "SELECT id, revision_id, colour, x0, y0, x1, y1, created_at "
            "FROM region WHERE wall_id=? AND layer=? ORDER BY revision_id, id",
            (wall_id, layer),
        ).fetchall()
        return jsonify(ok=True, layer=layer, regions=[dict(r) for r in rows])

    @app.get("/api/walls/<int:wall_id>/mismatches")
    def wall_mismatches(wall_id):
        db = get_db()
        wall = get_wall(db, wall_id)
        window = window_from_query(wall)
        result = analyse(db, wall_id, window)
        wrong = merge_cells(result["wrong_cells"])
        return jsonify(
            ok=True,
            window=window,
            cells=[{"colour": c, "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "bricks": (x1 - x0 + 1) * (y1 - y0 + 1)}
                   for x0, y0, x1, y1, c in wrong],
            by_colour=[
                {"colour": c, "bricks": n}
                for c, n in sorted(result["by_colour"].items())
            ],
        )

    @app.get("/api/walls/<int:wall_id>/orders")
    def list_orders(wall_id):
        db = get_db()
        get_wall(db, wall_id)
        rows = db.execute(
            "SELECT * FROM order_ WHERE wall_id=? ORDER BY id", (wall_id,)
        ).fetchall()
        return jsonify(ok=True, orders=[order_dict(r) for r in rows])

    @app.get("/api/orders/<int:order_id>")
    def get_order(order_id):
        db = get_db()
        return jsonify(ok=True, order=order_dict(load_order(db, order_id)))

    @app.post("/api/walls/<int:wall_id>/orders/preview")
    def preview_order(wall_id):
        db = get_db()
        wall = get_wall(db, wall_id)
        window = parse_window(payload(), wall)
        result = analyse(db, wall_id, window)
        items = order_items(result["wrong_cells"])
        return jsonify(
            ok=True, window=window, items=items,
            tiles=sum(i["bricks"] for i in items),
            by_colour=[
                {"colour": c, "bricks": n}
                for c, n in sorted(result["by_colour"].items())
            ],
        )

    @app.post("/api/walls/<int:wall_id>/orders")
    def create_order(wall_id):
        db = get_db()
        wall = get_wall(db, wall_id)
        window = parse_window(payload(), wall)

        open_row = db.execute(
            "SELECT id FROM order_ WHERE wall_id=? AND status='open'", (wall_id,)
        ).fetchone()
        if open_row is not None:
            fail(
                f"wall already has an open order (#{open_row['id']}); "
                "confirm it before opening another",
                409,
            )

        # Snapshot: design and as-built state at the moment the order opens.
        design_rev = current_revision(db, wall_id, "design")
        built_rev = current_revision(db, wall_id, "built")
        result = analyse(db, wall_id, window, design_rev, built_rev)
        items = order_items(result["wrong_cells"])
        if not items:
            fail("no wrongly laid bricks with a design colour in this window")
        tiles = sum(i["bricks"] for i in items)
        db.execute("BEGIN IMMEDIATE")
        try:
            cur = db.execute(
                "INSERT INTO order_ (wall_id, status, x0, y0, x1, y1, "
                "design_revision, built_revision, items, tiles, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (wall_id, "open", *window, design_rev, built_rev,
                 json.dumps(items, separators=(",", ":")), tiles, now_iso()),
            )
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            fail("wall already has an open order; confirm it first", 409)
        except Exception:
            db.rollback()
            raise
        return jsonify(ok=True, order=order_dict(load_order(db, cur.lastrowid))), 201

    @app.post("/api/orders/<int:order_id>/confirm")
    def confirm_order(order_id):
        """Apply the order's snapshot (its cells and colours) to as-built.

        Idempotent: confirming a completed order again changes nothing.  The
        order rows survive a restart, so pending orders can be confirmed later.
        """
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        try:
            row = load_order(db, order_id)
            if row["status"] == "done":
                db.rollback()
                return jsonify(ok=True, order=order_dict(row),
                               already_confirmed=True)
            items = json.loads(row["items"])
            window = (row["x0"], row["y0"], row["x1"], row["y1"])
            rev = current_revision(db, row["wall_id"], "built") + 1
            db.execute(
                "INSERT INTO revision (wall_id, kind, revision_no, created_at) "
                "VALUES (?,?,?,?)",
                (row["wall_id"], "built", rev, now_iso()),
            )
            stamp = now_iso()
            rows = []
            for it in items:
                hit = sq_rect(it["x0"], it["y0"], it["x1"], it["y1"], *window)
                if hit is None:
                    continue
                rows.append((row["wall_id"], "built", rev, it["colour"],
                             hit[0], hit[1], hit[2], hit[3], stamp))
            db.executemany(
                "INSERT INTO region (wall_id, layer, revision_id, colour, "
                "x0, y0, x1, y1, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                rows,
            )
            db.execute(
                "UPDATE order_ SET status='done', confirmed_at=? WHERE id=?",
                (now_iso(), order_id),
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
        row = load_order(db, order_id)
        painted = sum(
            (it["x1"] - it["x0"] + 1) * (it["y1"] - it["y0"] + 1) for it in items
        )
        return jsonify(ok=True, order=order_dict(row),
                       already_confirmed=False, painted=painted)

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
