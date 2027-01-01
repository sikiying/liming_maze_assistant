"""节点结束回图时，用接口核对相邻节点，用画面区分两组固定点位。"""

import cv2
import numpy as np


def linked_route_block(snapshot, step, direction):
    """按 map_list 中的行号（自下而上）校验预设方向确实可达。"""
    nodes = getattr(snapshot, "map_nodes", ())
    if not nodes or step != snapshot.column + 1:
        return None
    current = next((n for n in nodes if n.block_id == snapshot.current_block_id), None)
    if current is None or (current.area, current.column) != (snapshot.area, snapshot.column):
        return None
    column = [n for n in nodes if n.area == snapshot.area and n.column == step]
    labels = {1: ("中",), 2: ("下", "上"), 3: ("下", "中", "上")}.get(len(column), ())
    if direction not in labels or {n.row for n in column} != set(range(1, len(column) + 1)):
        return None
    row = labels.index(direction) + 1
    return next((n for n in column if n.row == row and n.block_id in current.next_block_id_list), None)


def return_target_column(image, middle, right):
    """在 833×469 地图上验证目标行的底座亮边。只选列，不移动用户的点击坐标。"""
    # 普通底座为青蓝色，EX 为粉紫色。两侧各有一道约 4×29 的竖直亮边，
    # 间距约 98 像素。取较弱的一侧，排除单根连线、人物、节点图标。
    blue, green, red = cv2.split(image)
    bright = (blue >= 215) & ((green >= 153) | (red >= 198))
    coverage = cv2.boxFilter(bright.astype(np.float32), -1, (4, 29))
    pair = np.minimum(coverage[:, :-98], coverage[:, 98:])

    def score(point):
        x, y = point
        # 两分支比三分支更靠近中间。搜索范围包含图标下方底座，避开顶部和撤退/返回栏。
        if not (90 <= x <= 743 and 60 <= y <= 391):
            return 0.0
        region = pair[max(85, y - 58):min(384, y + 80), x - 49 - 36:x - 49 + 37]
        return float(region.max())

    center_score, right_score = score(middle), score(right)
    # 两列同时亮、过渡帧或无高亮时，交给返回→出发流程处理。
    if center_score >= 0.42 and right_score < 0.32:
        return "middle"
    if right_score >= 0.42 and center_score < 0.32:
        return "right"
    return None
