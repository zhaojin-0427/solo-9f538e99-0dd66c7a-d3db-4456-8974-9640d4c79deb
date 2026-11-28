"""矩形几何工具。

所有矩形都使用半开整数区间 ``[x1, x2) x [y1, y2)``，砖数即面积
``(x2-x1)*(y2-y1)``，全程按矩形运算，绝不逐砖展开。
"""

from collections import namedtuple

Rect = namedtuple("Rect", "x1 y1 x2 y2")


def area(rect):
    """矩形覆盖的砖数。"""
    return (rect.x2 - rect.x1) * (rect.y2 - rect.y1)


def intersection(a, b):
    """两个矩形的交集，不相交返回 None。"""
    x1 = max(a.x1, b.x1)
    y1 = max(a.y1, b.y1)
    x2 = min(a.x2, b.x2)
    y2 = min(a.y2, b.y2)
    if x1 < x2 and y1 < y2:
        return Rect(x1, y1, x2, y2)
    return None


def _clip(rect, hole):
    """把 ``rect`` 中与 ``hole`` 重叠的部分挖掉，返回剩余的至多 4 个矩形。"""
    pieces = []
    # 左条
    if rect.x1 < hole.x1:
        pieces.append(Rect(rect.x1, rect.y1, hole.x1, rect.y2))
    # 右条
    if hole.x2 < rect.x2:
        pieces.append(Rect(hole.x2, rect.y1, rect.x2, rect.y2))
    # x 方向重叠的中间带，按 y 切上下两块
    band_x1 = max(rect.x1, hole.x1)
    band_x2 = min(rect.x2, hole.x2)
    if rect.y1 < hole.y1:
        pieces.append(Rect(band_x1, rect.y1, band_x2, hole.y1))
    if hole.y2 < rect.y2:
        pieces.append(Rect(band_x1, hole.y2, band_x2, rect.y2))
    return pieces


def insert_rect(cells, rect, color):
    """把带色矩形写入互斥分区表，重叠处以本次写入（后录）为准。

    ``cells`` 是 ``(Rect, color)`` 列表，矩形两两不重叠。返回新的分区表：
    与 ``rect`` 相交的旧分区只保留相交区之外的残片，相交区整体替换为新色。
    """
    result = []
    for cell, old_color in cells:
        overlap = intersection(cell, rect)
        if overlap is None:
            result.append((cell, old_color))
        else:
            result.extend((piece, old_color) for piece in _clip(cell, overlap))
    result.append((rect, color))
    return result


def _can_merge(a, b):
    """共整条边且并集仍为一个轴对齐矩形时可合并。

    要求两条边完全对齐（x 区间相同则上下拼，y 区间相同则左右拼）；
    仅部分重叠的 T 形/L 形并集不是矩形，拒绝合并。
    """
    if a.x1 == b.x1 and a.x2 == b.x2 and (a.y2 == b.y1 or b.y2 == a.y1):
        return True
    if a.y1 == b.y1 and a.y2 == b.y2 and (a.x2 == b.x1 or b.x2 == a.x1):
        return True
    return False


def _merge_pair(a, b):
    return Rect(
        min(a.x1, b.x1), min(a.y1, b.y1),
        max(a.x2, b.x2), max(a.y2, b.y2),
    )


def merge_rects(rects):
    """合并相邻矩形（共整条边且并集仍为矩形），整体迭代到不动点。

    每合并一对就从头重扫——合并产生的新矩形可能与更早的矩形变得可合并，
    例如先拼好上排、再与下排拼成整块。输入矩形互不重叠（来自互斥分区），
    每轮矩形数严格递减，必然终止。
    """
    pending = list(rects)
    while True:
        for i in range(len(pending)):
            pair = next((j for j in range(i + 1, len(pending))
                         if _can_merge(pending[i], pending[j])), None)
            if pair is not None:
                combined = _merge_pair(pending[i], pending[pair])
                pending = [r for k, r in enumerate(pending)
                           if k not in (i, pair)] + [combined]
                break
        else:
            break  # 一整轮没有可合并对，到达不动点
    pending.sort(key=lambda r: (r.y1, r.x1, r.x2, r.y2))
    return pending
