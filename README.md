# 马赛克返工台

壁画铺到一半改了设计，工头用这个页面登记**图样色**与**实铺色**、查全墙错色砖数、
圈选区域开返工单并确认完工。后端 Flask + SQLite，支持 `docker compose` 一键启动。

## 核心约束的实现方式

- **墙面最大 4000×4000**：所有坐标为半开整数区间 `[x1,x2)×[y1,y2)`，入参严格校验。
- **矩形登记、后录覆盖**：图样层 `design` 与实铺层 `laid` 各自维护一张**互斥分区表**
  （`cells`）。录入新色区时只取出与它 bbox 相交的分区，把相交部分切除后写回残片，
  相交区整体替换为新色——重叠处永远以后录颜色为准，不相交的色区完全不读写。
  原始登记流水保留在 `rect_log` 中。
- **统计与开单不逐砖展开**：错色计算是两套互斥分区的**矩形相交 + 面积求和**
  （`app/services.py::_wrong_pieces`），再按应换色号合并相邻矩形。全程没有
  「对每块砖建一行/循环到 4000×4000」之类的操作。
- **错色定义**：该砖图样指定了颜色、实铺也有颜色、且两者不同。实铺了但图样未指定
  颜色的砖不算错、不进返工单。
- **返工单**：单上每一项写明格区、应换色号（快照开单时的图样色）和砖数。
  - 数据库用部分唯一索引保证**同一时刻只有一张待完工单**；
  - 待完工期间仍可正常改稿、记工；
  - 确认完工按**原单**的格区与颜色写入实铺层（日志 `source=order`），
    之后的错色统计按**现稿**重新计算；
  - 重复确认直接返回原单且 `applied=false`，实铺不动（幂等）；
  - 单据状态在 SQLite 中持久化，**进程重启后**待完工单仍可确认。

## 目录结构

```
app/
  geometry.py    矩形相交/挖切/相邻合并（纯函数）
  db.py          SQLite 连接与建表
  services.py    业务逻辑：色区写入、错色统计、返工单生命周期
  routes.py      HTTP 路由
  templates/index.html  单页前端（Canvas 可视化 + 鼠标圈选）
tests/           pytest 用例（几何、服务层、HTTP、重启持久化）
Dockerfile / docker-compose.yml
```

## 启动方式

### docker compose（推荐）

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000
```

数据库位于命名卷 `mosaic-data` 的 `/data/mosaic.db`，容器重建不丢数据。

### 本地运行

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python wsgi.py            # 或 flask --app wsgi:app run
```

### 测试

```bash
pip install -r requirements.txt pytest
pytest -q
```

## HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/wall` / PUT `/api/wall` | 查看/设置墙宽高（1..4000，不能缩到小于已有色区） |
| POST | `/api/rects/design`、`/api/rects/laid` | 登记带色矩形 `{x1,y1,x2,y2,color}` |
| GET | `/api/rects/<layer>` | 查看该层当前互斥色区 |
| GET | `/api/logs?layer=` | 改稿/记工/返工施工流水 |
| POST | `/api/wrong/count` | 全墙或圈选区域错色砖数（body 为空表示全墙） |
| POST | `/api/wrong/rects` | 错色明细：格区、应换色号、砖数（同色相邻已合并） |
| POST | `/api/orders` | 按圈选区域开返工单（已有待完工单时返回 409） |
| GET | `/api/orders`、`/api/orders/<id>` | 返工单列表/详情 |
| POST | `/api/orders/<id>/complete` | 确认完工（幂等，返回 `applied` 表示本次是否真正施工） |

## 前端用法

- 顶部三个视图切换：图样色 / 实铺色 / 错色叠加；
- 画布上按住鼠标拖出红色虚线框即圈选格区，也可手填坐标；
- 「查错色砖数」按当前圈选统计，「按圈选开返工单」生成待完工单；
- 右侧面板登记色区（重叠处以本次为准）、查看流水、确认完工。
