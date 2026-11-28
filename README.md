# 马赛克返工台

Flask + SQLite 的墙面马赛克返工管理页。设计图样和实铺记录都以**整数矩形色区**
登记（不按砖存储），同层重叠处**后登记的颜色为准**。整墙统计、圈选统计和返工
单都直接在矩形的并集/差集上计算，不做逐砖展开；4000×4000 的墙面也只需按色区
数量开销。

## 启动

```bash
docker compose up --build
```

打开 <http://localhost:8000>。数据库落在 compose 卷 `mosaic-data` 的
`/data/mosaic.sqlite3`，重启容器后墙、色区和工单都还在。

本机不带 Docker 也可以直接跑：

```bash
python3 -m pip install -r requirements.txt
python3 -m mosaic.app          # 或 MOSAIC_DB=/tmp/m.sqlite3 PORT=8000 ...
```

## 用法

1. 新建墙面（宽、高 1–4000 砖）。
2. 左侧选“设计图样”或“实铺记录”，在画布上拖拽画矩形，或填坐标按“按坐标登记”；
   色号取 0–1000000 的整数。实铺还可以登记“无颜色”矩形，表示未铺/未定色。
3. “整墙错色砖数”统计全墙；在画布拖拽（模式选“拖拽圈选区域”）后点“统计圈选区域”。
4. “预览圈选区返工”先看单；“开返工单”生成待完工单。每面墙同时只允许一张
   待完工单，但开单期间仍可继续改图样和实铺。
5. 工单卡片上的“确认完工”把**开单时快照的格区与色号**写回实铺，只改单上的
   矩形，不碰其它位置；重复确认不会再次改动实铺。未完工的单重启后仍可确认。
   后续返工按确认时刻的现稿重新计算。

## 错色定义

- 实铺色与设计色不同（且两者都有颜色）→ 错色砖。
- 设计定了色、实铺没有颜色（含“无颜色”矩形）→ 记为未铺，不算错色。
- 设计没有颜色 → 无论实铺如何都不算错色，也不会进返工单。

返工单只列“已铺错且图样指定了颜色”的砖，按色号汇总，每条给出格区矩形和砖数。

## API 摘要

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET/POST | `/api/walls` | 列墙面 / 新建墙面 |
| GET | `/api/walls/<id>` | 墙面详情、当前修订号、待完工单 |
| POST | `/api/walls/<id>/regions` | 批量登记矩形色区（`layer`: design/build） |
| GET | `/api/walls/<id>/regions?layer=` | 列出已登记矩形 |
| GET | `/api/walls/<id>/stats[?x0&y0&x1&y1]` | 错色砖数（整墙或窗口） |
| GET | `/api/walls/<id>/mismatches[?…]` | 错色格区矩形 |
| POST | `/api/walls/<id>/orders/preview` | 预览返工单（窗口） |
| POST | `/api/walls/<id>/orders` | 开返工单（窗口） |
| GET | `/api/walls/<id>/orders` | 该墙工单列表 |
| POST | `/api/orders/<id>/confirm` | 确认完工（幂等） |

## 测试

```bash
python3 -m pytest -q
```
