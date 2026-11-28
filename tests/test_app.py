"""Behavioural tests for the mosaic rework tracker.

Every test drives the HTTP API, mirroring what the web page does.
"""

import os
import random
import sqlite3
import tempfile

import pytest

from mosaic import create_app


@pytest.fixture()
def app():
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    application = create_app(path)
    application.config["TESTING"] = True
    application.db_path = path
    yield application
    os.unlink(path)


@pytest.fixture()
def client(app):
    return app.test_client()


def new_wall(client, width=20, height=20, name="wall"):
    res = client.post("/api/walls", json={"width": width, "height": height,
                                          "name": name})
    assert res.status_code == 201
    return res.get_json()["wall"]["id"]


def record(client, wall_id, layer, *rects):
    res = client.post(f"/api/walls/{wall_id}/regions",
                      json={"layer": layer, "regions": list(rects)})
    assert res.status_code == 201, res.get_json()
    return res.get_json()


def rect(colour, x0, y0, x1, y1):
    return {"colour": colour, "x0": x0, "y0": y0, "x1": x1, "y1": y1}


def stats(client, wall_id, **kw):
    res = client.get(f"/api/walls/{wall_id}/stats", query_string=kw)
    assert res.status_code == 200
    return res.get_json()


def test_later_rectangles_win_within_layer(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 19, 19))
    record(client, wall, "design", rect(2, 5, 5, 9, 9))
    record(client, wall, "built", rect(1, 0, 0, 19, 19))
    result = stats(client, wall)
    assert result["wrong_bricks"] == 25
    assert result["by_colour"] == [{"colour": 2, "bricks": 25}]
    # The same batch keeps recording order: the later rectangle wins too.
    record(client, wall, "design", rect(3, 5, 5, 9, 9), rect(4, 6, 6, 8, 8))
    assert stats(client, wall)["by_colour"] == [
        {"colour": 3, "bricks": 16}, {"colour": 4, "bricks": 9},
    ]


def test_whole_wall_mismatch_count_on_large_wall(client):
    wall = new_wall(client, 4000, 4000)
    record(client, wall, "design", rect(7, 0, 0, 3999, 3999))
    record(client, wall, "built", rect(7, 0, 0, 1999, 3999),
           rect(8, 2000, 0, 3999, 3999))
    result = stats(client, wall)
    assert result["design_bricks"] == 4000 * 4000
    assert result["wrong_bricks"] == 2000 * 4000
    assert result["by_colour"] == [{"colour": 7, "bricks": 8000000}]


def test_design_without_colour_is_never_wrong(client):
    wall = new_wall(client)
    record(client, wall, "built", rect(3, 0, 0, 19, 19))
    record(client, wall, "design", rect(None, 0, 0, 19, 19),
           rect(5, 0, 0, 4, 4))
    result = stats(client, wall)
    assert result["wrong_bricks"] == 25
    assert result["unpainted_bricks"] == 0


def test_wrong_requires_both_a_design_colour_and_a_different_built_colour(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 9, 9))
    result = stats(client, wall)
    assert result["wrong_bricks"] == 0
    assert result["unpainted_bricks"] == 100
    record(client, wall, "built", rect(None, 0, 0, 9, 9))
    assert stats(client, wall)["wrong_bricks"] == 0
    assert stats(client, wall)["unpainted_bricks"] == 100


def test_window_limits_stats(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 19, 19), rect(2, 10, 10, 19, 19))
    record(client, wall, "built", rect(1, 0, 0, 19, 19))
    whole = stats(client, wall)
    part = stats(client, wall, x0=10, y0=10, x1=19, y1=19)
    assert whole["wrong_bricks"] == 100
    assert part["wrong_bricks"] == 100
    assert part["design_bricks"] == 100
    corner = stats(client, wall, x0=0, y0=0, x1=4, y1=4)
    assert corner["wrong_bricks"] == 0


def test_order_lists_only_wrong_bricks_with_design_colour(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 19, 19),
           rect(None, 0, 15, 19, 19), rect(2, 2, 2, 4, 4))
    # Built colour 1 everywhere below row 15, colour 3 at brick (3,3);
    # rows 15-19 have no as-built colour at all, so they are not "wrong".
    record(client, wall, "built", rect(1, 0, 0, 19, 14), rect(3, 3, 3, 3, 3))
    res = client.post(f"/api/walls/{wall}/orders/preview",
                      json={"x0": 0, "y0": 0, "x1": 19, "y1": 19})
    assert res.status_code == 200
    data = res.get_json()
    assert all(it["colour"] == 2 for it in data["items"])
    assert sum(it["bricks"] for it in data["items"]) == 9
    assert data["tiles"] == 9


def test_only_one_open_order_per_wall(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 19, 19))
    record(client, wall, "built", rect(2, 0, 0, 19, 19))
    first = client.post(f"/api/walls/{wall}/orders",
                        json={"x0": 0, "y0": 0, "x1": 19, "y1": 19})
    assert first.status_code == 201
    second = client.post(f"/api/walls/{wall}/orders",
                         json={"x0": 0, "y0": 0, "x1": 19, "y1": 19})
    assert second.status_code == 409
    assert "open order" in second.get_json()["error"]


def test_order_requires_something_to_rework(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 19, 19))
    record(client, wall, "built", rect(1, 0, 0, 19, 19))
    res = client.post(f"/api/walls/{wall}/orders",
                      json={"x0": 0, "y0": 0, "x1": 19, "y1": 19})
    assert res.status_code == 400


def test_design_edits_allowed_while_order_open(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 19, 19))
    record(client, wall, "built", rect(2, 0, 0, 9, 9))
    res = client.post(f"/api/walls/{wall}/orders",
                      json={"x0": 0, "y0": 0, "x1": 9, "y1": 9})
    assert res.status_code == 201
    order = res.get_json()["order"]
    # Rework the design while the order is pending; the order keeps its
    # original lines and the design change becomes a new pending error.
    record(client, wall, "design", rect(4, 5, 5, 9, 9))
    listed = client.get(f"/api/walls/{wall}/orders").get_json()["orders"]
    assert listed[0]["items"] == order["items"]


def test_confirm_applies_order_lines_and_keeps_later_rework(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 19, 19))
    record(client, wall, "built", rect(2, 0, 0, 9, 9), rect(2, 10, 10, 19, 19))
    res = client.post(f"/api/walls/{wall}/orders",
                      json={"x0": 0, "y0": 0, "x1": 9, "y1": 9})
    order = res.get_json()["order"]
    assert order["items"] == [{"colour": 1, "x0": 0, "y0": 0, "x1": 9,
                               "y1": 9, "bricks": 100}]
    done = client.post(f"/api/orders/{order['id']}/confirm")
    assert done.status_code == 200
    assert done.get_json()["already_confirmed"] is False
    after = stats(client, wall)
    # Only the ordered region was touched; the rest is still wrong.
    assert after["wrong_bricks"] == 100
    assert after["by_colour"] == [{"colour": 1, "bricks": 100}]


def test_confirmation_uses_original_cells_even_after_design_edit(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 19, 19),
           rect(2, 2, 2, 4, 4))
    record(client, wall, "built", rect(1, 0, 0, 19, 19))
    res = client.post(f"/api/walls/{wall}/orders",
                      json={"x0": 0, "y0": 0, "x1": 19, "y1": 19})
    order = res.get_json()["order"]
    # The design now says the area is colour 5, but the order snapshot says 2.
    record(client, wall, "design", rect(5, 2, 2, 4, 4))
    client.post(f"/api/orders/{order['id']}/confirm")
    # As-built was painted colour 2 by the original order, so the new design
    # colour 5 shows up as the remaining error.
    after = stats(client, wall)
    assert after["by_colour"] == [{"colour": 5, "bricks": 9}]


def test_repeat_confirmation_is_a_no_op(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 19, 19))
    record(client, wall, "built", rect(2, 0, 0, 19, 19))
    order = client.post(f"/api/walls/{wall}/orders",
                        json={"x0": 0, "y0": 0, "x1": 19, "y1": 19}).get_json()["order"]
    first = client.post(f"/api/orders/{order['id']}/confirm").get_json()
    assert first["already_confirmed"] is False
    rev_after = client.get(f"/api/walls/{wall}").get_json()["built_revision"]
    second = client.post(f"/api/orders/{order['id']}/confirm").get_json()
    assert second["already_confirmed"] is True
    detail = client.get(f"/api/walls/{wall}").get_json()
    assert detail["built_revision"] == rev_after
    assert stats(client, wall)["wrong_bricks"] == 0


def test_pending_order_survives_restart(app, client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 9, 9))
    record(client, wall, "built", rect(2, 0, 0, 9, 9))
    order = client.post(f"/api/walls/{wall}/orders",
                        json={"x0": 0, "y0": 0, "x1": 9, "y1": 9}).get_json()["order"]

    restarted = create_app(app.db_path)
    restarted.config["TESTING"] = True
    fresh = restarted.test_client()
    pending = fresh.get(f"/api/walls/{wall}").get_json()
    assert pending["open_order_id"] == order["id"]
    done = fresh.post(f"/api/orders/{order['id']}/confirm").get_json()
    assert done["already_confirmed"] is False
    assert stats(fresh, wall)["wrong_bricks"] == 0


def test_second_rework_uses_current_design(client):
    wall = new_wall(client)
    record(client, wall, "design", rect(1, 0, 0, 9, 9))
    record(client, wall, "built", rect(2, 0, 0, 9, 9), rect(1, 10, 0, 19, 9))
    first = client.post(f"/api/walls/{wall}/orders",
                        json={"x0": 0, "y0": 0, "x1": 9, "y1": 9}).get_json()["order"]
    client.post(f"/api/orders/{first['id']}/confirm")
    record(client, wall, "design", rect(7, 10, 0, 19, 9))
    second = client.post(f"/api/walls/{wall}/orders",
                         json={"x0": 10, "y0": 0, "x1": 19, "y1": 9}).get_json()["order"]
    assert second["items"] == [{"colour": 7, "x0": 10, "y0": 0, "x1": 19,
                                "y1": 9, "bricks": 100}]
    client.post(f"/api/orders/{second['id']}/confirm")
    assert stats(client, wall)["wrong_bricks"] == 0


def test_regions_outside_wall_rejected(client):
    wall = new_wall(client, 10, 10)
    res = client.post(f"/api/walls/{wall}/regions", json={"layer": "design",
                       "regions": [rect(1, 0, 0, 10, 3)]})
    assert res.status_code == 400
    res = client.post(f"/api/walls/{wall}/orders", json={"x0": 0, "y0": 0,
                       "x1": 10, "y1": 3})
    assert res.status_code == 400


def test_wall_size_limits(client):
    res = client.post("/api/walls", json={"width": 4001, "height": 10})
    assert res.status_code == 400
    res = client.post("/api/walls", json={"width": 0, "height": 10})
    assert res.status_code == 400
    assert new_wall(client, 4000, 4000) is not None


def test_revisions_are_recorded_per_batch(client):
    wall = new_wall(client)
    first = record(client, wall, "design", rect(1, 0, 0, 19, 19))
    second = record(client, wall, "design", rect(2, 5, 5, 5, 5))
    assert first["revision"] == 1
    assert second["revision"] == 2
    rows = client.get(f"/api/walls/{wall}/regions?layer=design").get_json()
    assert [r["revision_id"] for r in rows["regions"]] == [1, 2]


def test_mismatch_cells_cover_exactly_the_wrong_bricks(client):
    wall = new_wall(client, 50, 50)
    record(client, wall, "design", rect(1, 0, 0, 24, 49), rect(2, 25, 0, 49, 49))
    record(client, wall, "built", rect(1, 0, 0, 49, 49))
    data = client.get(f"/api/walls/{wall}/mismatches").get_json()
    assert [c["colour"] for c in data["cells"]] == [2]
    assert sum(c["bricks"] for c in data["cells"]) == 25 * 50


def test_random_small_walls_match_brute_force(client):
    """Compare the rectangle sweep with a brick-by-brick oracle."""
    rng = random.Random(42)
    for trial in range(6):
        w = rng.randint(5, 12)
        h = rng.randint(5, 12)
        wall = new_wall(client, w, h)
        design = []
        built = []
        def rand_rect(colour):
            ax, bx = sorted([rng.randrange(0, w), rng.randrange(0, w)])
            ay, by = sorted([rng.randrange(0, h), rng.randrange(0, h)])
            return rect(colour, ax, ay, bx, by)

        for _ in range(4):
            design.append(rand_rect(rng.choice([None, 1, 2, 3])))
            built.append(rand_rect(rng.choice([None, 1, 2, 3])))
        record(client, wall, "design", *design)
        record(client, wall, "built", *built)

        def resolve(layer, x, y):
            colour = None
            for r in layer:
                if r["x0"] <= x <= r["x1"] and r["y0"] <= y <= r["y1"]:
                    colour = r["colour"]
            return colour

        expected = 0
        for x in range(w):
            for y in range(h):
                d = resolve(design, x, y)
                b = resolve(built, x, y)
                if d is not None and b is not None and b != d:
                    expected += 1
        assert stats(client, wall)["wrong_bricks"] == expected
        order = client.post(f"/api/walls/{wall}/orders",
                            json={"x0": 0, "y0": 0, "x1": w - 1, "y1": h - 1})
        if expected == 0:
            assert order.status_code == 400
        else:
            assert order.status_code == 201
            assert order.get_json()["order"]["tiles"] == expected


def test_large_wall_statistics_do_not_expand_bricks(client):
    """6000 rectangles on a 4000x4000 wall must stay fast and exact."""
    import time
    wall = new_wall(client, 4000, 4000)
    rng = random.Random(7)

    def batch(count, lo, span):
        out = []
        for _ in range(count):
            x0 = rng.randrange(0, 4000)
            y0 = rng.randrange(0, 4000)
            out.append(rect(rng.randrange(1, 9), x0, y0,
                            min(3999, x0 + rng.randrange(1, span)),
                            min(3999, y0 + rng.randrange(1, span))))
        return out

    record(client, wall, "design", *batch(1500, 1, 300))
    record(client, wall, "built", *batch(1500, 1, 300))
    started = time.time()
    result = stats(client, wall)
    elapsed = time.time() - started
    assert elapsed < 5, f"stats took {elapsed:.2f}s"
    assert result["design_bricks"] > 0


def test_random_walls_are_fully_fixed_by_confirm(client):
    rng = random.Random(99)
    for _ in range(5):
        w = rng.randint(4, 10)
        h = rng.randint(4, 10)
        wall = new_wall(client, w, h)

        def rand_rect(colour):
            ax, bx = sorted([rng.randrange(0, w), rng.randrange(0, w)])
            ay, by = sorted([rng.randrange(0, h), rng.randrange(0, h)])
            return rect(colour, ax, ay, bx, by)

        record(client, wall, "design", *[
            rand_rect(rng.choice([None, 4, 5, 6])) for _ in range(3)
        ])
        record(client, wall, "built", *[
            rand_rect(rng.choice([None, 4, 5, 6])) for _ in range(3)
        ])
        order = client.post(f"/api/walls/{wall}/orders",
                            json={"x0": 0, "y0": 0, "x1": w - 1,
                                  "y1": h - 1})
        if order.status_code == 400:
            assert stats(client, wall)["wrong_bricks"] == 0
            continue
        order = order.get_json()["order"]
        assert order["tiles"] == stats(client, wall)["wrong_bricks"]
        client.post(f"/api/orders/{order['id']}/confirm")
        assert stats(client, wall)["wrong_bricks"] == 0


def test_order_lines_report_region_colour_and_count(client):
    wall = new_wall(client, 12, 12)
    record(client, wall, "design", rect(1, 0, 0, 5, 5), rect(2, 6, 6, 11, 11))
    record(client, wall, "built", rect(3, 0, 0, 11, 11))
    order = client.post(f"/api/walls/{wall}/orders",
                        json={"x0": 0, "y0": 0, "x1": 11, "y1": 11})
    assert order.status_code == 201
    items = order.get_json()["order"]["items"]
    # Every line names a colour, a region and the brick count.
    for it in items:
        assert set(it) == {"colour", "x0", "y0", "x1", "y1", "bricks"}
        assert it["bricks"] == (it["x1"] - it["x0"] + 1) * (it["y1"] - it["y0"] + 1)
    assert sum(it["bricks"] for it in items) == 36 + 36
    assert sorted({it["colour"] for it in items}) == [1, 2]
