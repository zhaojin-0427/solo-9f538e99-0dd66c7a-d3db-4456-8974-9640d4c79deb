import sqlite3

import pytest

from app import create_app
from app import services
from app.db import init_db
from app.geometry import Rect, area, insert_rect, intersection, merge_rects


# ------------------------------------------------------------ 纯几何

def test_insert_rect_overwrite():
    cells = [(Rect(0, 0, 10, 10), "A")]
    cells = insert_rect(cells, Rect(2, 2, 8, 8), "B")
    # 旧矩形被切成框，总面积守恒
    assert sum(area(r) for r, _ in cells) == 100
    b = [(r, c) for r, c in cells if c == "B"]
    assert len(b) == 1 and area(b[0][0]) == 36
    # 再录一个跨块矩形，相交处全部归新色
    cells = insert_rect(cells, Rect(5, 0, 15, 10), "C")
    assert sum(area(r) for r, _ in cells) == 150
    c_area = sum(area(r) for r, c in cells if c == "C")
    assert c_area == 100


def test_merge_adjacent():
    rects = [Rect(0, 0, 5, 2), Rect(5, 0, 10, 2), Rect(0, 2, 10, 4)]
    # 反复合并到不动点：先拼上排，再与下排拼成整矩形
    merged = merge_rects(rects)
    assert merged == [Rect(0, 0, 10, 4)]
    # 仅角相接不合并
    corner = merge_rects([Rect(0, 0, 2, 2), Rect(2, 2, 4, 4)])
    assert len(corner) == 2
    # 共边但宽度不齐（并集非矩形）不合并
    uneven = merge_rects([Rect(0, 0, 5, 2), Rect(0, 2, 3, 4)])
    assert len(uneven) == 2


def test_intersection():
    assert intersection(Rect(0, 0, 5, 5), Rect(3, 3, 8, 8)) == Rect(3, 3, 5, 5)
    assert intersection(Rect(0, 0, 1, 1), Rect(1, 0, 2, 1)) is None


# ------------------------------------------------------------ 服务层

@pytest.fixture()
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "test.db")
    c.row_factory = sqlite3.Row
    init_db(c)
    yield c
    c.close()


def add(conn, layer, x1, y1, x2, y2, color):
    services._apply_rect(conn, layer, Rect(x1, y1, x2, y2), color)


def test_wall_default_and_bounds(conn):
    assert services.get_wall(conn) == {"width": 4000, "height": 4000}
    with pytest.raises(services.ServiceError):
        services.add_rect(conn, "design",
                          {"x1": 0, "y1": 0, "x2": 4001, "y2": 1, "color": "X"})
    with pytest.raises(services.ServiceError):
        services.add_rect(conn, "design",
                          {"x1": 5, "y1": 0, "x2": 5, "y2": 1, "color": "X"})


def test_later_color_wins_and_only_touched_cells(conn):
    add(conn, "design", 0, 0, 10, 10, "A")
    add(conn, "design", 2, 2, 8, 8, "B")
    cells = services.list_cells(conn, "design")
    assert sum(c["count"] for c in cells) == 100
    assert sorted(c["color"] for c in cells).count("A") == 4  # 框的四块残片
    # 之后再录，覆盖上一录
    add(conn, "design", 0, 0, 10, 10, "C")
    cells = services.list_cells(conn, "design")
    assert cells == [{"x1": 0, "y1": 0, "x2": 10, "y2": 10,
                      "color": "C", "count": 100}]


def test_wrong_count_whole_wall_and_region(conn):
    add(conn, "design", 0, 0, 10, 10, "A")
    add(conn, "laid", 0, 0, 10, 10, "B")       # 全错 100
    add(conn, "laid", 0, 0, 4, 10, "A")        # 修对 40
    # 未指定图样色的实铺不算错
    add(conn, "design", 20, 20, 25, 25, "A")
    add(conn, "laid", 30, 30, 32, 32, "Z")
    res = services.wrong_count(conn)
    assert res["wrong_count"] == 60
    sub = services.wrong_count(conn, {"x1": 4, "y1": 0, "x2": 10, "y2": 10})
    assert sub["wrong_count"] == 60
    sub2 = services.wrong_count(conn, {"x1": 0, "y1": 0, "x2": 4, "y2": 10})
    assert sub2["wrong_count"] == 0


def test_order_lifecycle_and_idempotent_complete(conn):
    add(conn, "design", 0, 0, 10, 10, "A")
    add(conn, "laid", 0, 0, 10, 10, "B")
    order = services.create_order(conn, {"x1": 0, "y1": 0, "x2": 10, "y2": 10})
    assert order["status"] == "open"
    assert order["total_count"] == 100
    assert order["items"][0]["color"] == "A"

    # 一次只允许一张待完工单
    with pytest.raises(services.ServiceError) as ei:
        services.create_order(conn, {"x1": 0, "y1": 0, "x2": 5, "y2": 5})
    assert ei.value.status == 409

    # 开单期间仍可改稿
    add(conn, "design", 0, 0, 5, 5, "C")
    order2, applied = services.complete_order(conn, order["id"])
    assert applied is True
    # 按原单（A 色）施工，不按改后的 C
    laid = services.list_cells(conn, "laid")
    assert laid == [{"x1": 0, "y1": 0, "x2": 10, "y2": 10,
                     "color": "A", "count": 100}]
    # 后续返工按现稿算：左上角现稿是 C，实铺是 A，重新出错
    res = services.wrong_count(conn)
    assert res["wrong_count"] == 25

    # 重复确认幂等，不改实铺
    before = services.list_cells(conn, "laid")
    again, applied = services.complete_order(conn, order["id"])
    assert applied is False
    assert services.list_cells(conn, "laid") == before


def test_order_persists_and_completes_after_reopen(tmp_path):
    path = tmp_path / "persist.db"
    c1 = sqlite3.connect(path); c1.row_factory = sqlite3.Row; init_db(c1)
    add(c1, "design", 0, 0, 6, 6, "A")
    add(c1, "laid", 0, 0, 6, 6, "B")
    order = services.create_order(c1, {"x1": 0, "y1": 0, "x2": 6, "y2": 6})
    c1.close()
    # 模拟重启
    c2 = sqlite3.connect(path); c2.row_factory = sqlite3.Row; init_db(c2)
    assert services.get_order(c2, order["id"])["status"] == "open"
    _, applied = services.complete_order(c2, order["id"])
    assert applied is True
    assert services.wrong_count(c2)["wrong_count"] == 0
    c2.close()


def test_order_only_lists_wrong_with_design_color(conn):
    # 实铺了但图样没指定颜色 → 不开进返工单
    add(conn, "laid", 0, 0, 8, 8, "B")
    with pytest.raises(services.ServiceError):
        services.create_order(conn, {"x1": 0, "y1": 0, "x2": 8, "y2": 8})
    # 图样指定后才出错
    add(conn, "design", 0, 0, 8, 8, "A")
    order = services.create_order(conn, {"x1": 0, "y1": 0, "x2": 8, "y2": 8})
    assert order["total_count"] == 64


def test_partial_region_order_and_merge(conn):
    add(conn, "design", 0, 0, 10, 10, "A")
    add(conn, "laid", 0, 0, 10, 10, "B")
    add(conn, "design", 0, 5, 10, 10, "C")  # 下半墙改成 C
    detail = services.wrong_rects(conn)
    # 上半墙两个同色 A 残片共整条边，合并为一个 50 块色区；下半为 C 50 块
    by_color = {it["color"]: it["count"] for it in detail["items"]}
    assert by_color == {"A": 50, "C": 50}
    # 只圈左上 5x5：返工单只含圈选范围内的错砖
    order = services.create_order(conn, {"x1": 0, "y1": 0, "x2": 5, "y2": 5})
    assert order["total_count"] == 25
    assert len(order["items"]) == 1
    services.complete_order(conn, order["id"])
    assert services.wrong_count(conn)["wrong_count"] == 75


def test_laid_records_during_open_order_allowed(conn):
    add(conn, "design", 0, 0, 10, 10, "A")
    add(conn, "laid", 0, 0, 10, 10, "B")
    order = services.create_order(conn, {"x1": 0, "y1": 0, "x2": 10, "y2": 10})
    # 待完工期间继续记工：人工先把右半铺成 A
    add(conn, "laid", 5, 0, 10, 10, "A")
    services.complete_order(conn, order["id"])
    assert services.wrong_count(conn)["wrong_count"] == 0
    logs = services.list_logs(conn)
    sources = [l["source"] for l in logs]
    assert "order" in sources and sources.count("order") == 1


def test_complete_rolls_back_atomically(conn, monkeypatch):
    add(conn, "design", 0, 0, 10, 10, "A")
    add(conn, "laid", 0, 0, 10, 10, "B")
    order = services.create_order(conn, {"x1": 0, "y1": 0, "x2": 10, "y2": 10})
    real = services._apply_rect
    calls = {"n": 0}

    def flaky(c, layer, rect, color, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("模拟写入失败")
        return real(c, layer, rect, color, **kw)

    monkeypatch.setattr(services, "_apply_rect", flaky)
    with pytest.raises(sqlite3.OperationalError):
        services.complete_order(conn, order["id"])
    monkeypatch.undo()
    # 单据仍待完工，实铺未动，之后可正常确认
    assert services.get_order(conn, order["id"])["status"] == "open"
    services.complete_order(conn, order["id"])
    assert services.wrong_count(conn)["wrong_count"] == 0


# ------------------------------------------------------------ HTTP 层

@pytest.fixture()
def client(tmp_path):
    app = create_app(db_path=str(tmp_path / "web.db"))
    app.config.update(TESTING=True)
    return app.test_client()


def post(client, url, payload):
    return client.post(url, json=payload)


def test_api_full_flow(client):
    r = client.get("/api/health"); assert r.status_code == 200
    assert client.get("/").status_code == 200

    post(client, "/api/rects/design",
         {"x1": 0, "y1": 0, "x2": 12, "y2": 8, "color": "#3b82f6"})
    post(client, "/api/rects/laid",
         {"x1": 0, "y1": 0, "x2": 12, "y2": 8, "color": "#ef4444"})
    r = client.post("/api/wrong/count", json={})
    assert r.get_json()["wrong_count"] == 96

    r = post(client, "/api/orders", {"x1": 0, "y1": 0, "x2": 12, "y2": 8})
    assert r.status_code == 201
    oid = r.get_json()["id"]

    r = client.post(f"/api/orders/{oid}/complete", json={})
    assert r.get_json()["applied"] is True
    r2 = client.post(f"/api/orders/{oid}/complete", json={})
    assert r2.get_json()["applied"] is False
    assert client.post("/api/wrong/count", json={}).get_json()["wrong_count"] == 0


def test_api_validation_and_409(client):
    r = post(client, "/api/rects/design",
             {"x1": 0, "y1": 0, "x2": 1, "y2": 1, "color": ""})
    assert r.status_code == 400
    post(client, "/api/rects/design",
         {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "color": "A"})
    post(client, "/api/rects/laid",
         {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "color": "B"})
    post(client, "/api/orders", {"x1": 0, "y1": 0, "x2": 5, "y2": 5})
    r = post(client, "/api/orders", {"x1": 0, "y1": 0, "x2": 5, "y2": 5})
    assert r.status_code == 409
    assert client.get("/api/orders/999").status_code == 404


def test_wall_configure_shrink_guard(client):
    post(client, "/api/rects/design",
         {"x1": 0, "y1": 0, "x2": 100, "y2": 100, "color": "A"})
    r = client.put("/api/wall", json={"width": 50, "height": 50})
    assert r.status_code == 400
    r = client.put("/api/wall", json={"width": 200, "height": 200})
    assert r.status_code == 200 and r.get_json()["width"] == 200
