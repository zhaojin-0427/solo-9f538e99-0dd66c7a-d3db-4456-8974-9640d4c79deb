"""SQLite 连接与建表。"""

import sqlite3

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rect_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    layer      TEXT NOT NULL CHECK (layer IN ('design', 'laid')),
    x1         INTEGER NOT NULL,
    y1         INTEGER NOT NULL,
    x2         INTEGER NOT NULL,
    y2         INTEGER NOT NULL,
    color      TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT 'manual',
    order_id   INTEGER,
    created_at TEXT NOT NULL
);

-- 互斥分区表：同一 layer 的任意两个分区不重叠，颜色为该区域当前生效色
CREATE TABLE IF NOT EXISTS cells (
    layer TEXT NOT NULL CHECK (layer IN ('design', 'laid')),
    x1    INTEGER NOT NULL,
    y1    INTEGER NOT NULL,
    x2    INTEGER NOT NULL,
    y2    INTEGER NOT NULL,
    color TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cells_layer_box
    ON cells (layer, x1, y1, x2, y2);

CREATE TABLE IF NOT EXISTS orders (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    status       TEXT NOT NULL CHECK (status IN ('open', 'done')),
    x1           INTEGER NOT NULL,
    y1           INTEGER NOT NULL,
    x2           INTEGER NOT NULL,
    y2           INTEGER NOT NULL,
    note         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    completed_at TEXT
);

-- 同一时刻只允许一张待完工返工单
CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_single_open
    ON orders (status) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS order_items (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders (id),
    x1       INTEGER NOT NULL,
    y1       INTEGER NOT NULL,
    x2       INTEGER NOT NULL,
    y2       INTEGER NOT NULL,
    color    TEXT NOT NULL,
    count    INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_order_items_order
    ON order_items (order_id);
"""


def get_db():
    if "db" not in g:
        conn = sqlite3.connect(current_app.config["DB_PATH"], timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 10000")
        g.db = conn
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(conn):
    conn.executescript(SCHEMA)
    conn.commit()
