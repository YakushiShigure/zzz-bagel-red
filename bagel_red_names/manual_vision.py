"""独立模式的仓库预筛。只读标准化 RGB 画面，具体名称由详情页二次确认。"""

from __future__ import annotations

import re
import unicodedata
from types import SimpleNamespace

import cv2
import numpy as np
from one_dragon.base.geometry.point import Point


_POINTS = tuple(Point(267 + 104 * i, 897) for i in range(5))
_TEXT_AREAS = {
    # 截取文字并避开相邻的快捷键、图标和硬币数。
    "放入仓库": (262, 1000, 395, 1052),
    "批量出售": (1116, 900, 1233, 946),
    "返回研究站": (1701, 1001, 1839, 1052),
    "仓库数量": (1099, 217, 1290, 261),
}


def _valid(frame) -> bool:
    return (isinstance(frame, np.ndarray) and frame.shape == (1080, 1920, 3)
            and frame.dtype == np.uint8)


def _left_slot(frame, p: Point) -> bool:
    # 仓库右侧是旧库存，左下方的安全箱和左上方的携带格才可检查。
    return (_valid(frame) and p.x in (267, 371, 475, 579, 683, 787)
            and (217 <= p.y <= 730 or (p.y == 897 and p.x <= 683)))


class _Vision:
    @staticmethod
    def identify_quality(frame, point: Point) -> str:
        """卡面两边均需有饱和红色底纹，避免把金色卡上的红色图案算作 Z。"""
        if not _left_slot(frame, point):
            return "?"
        x, y = point.x, point.y
        for offset in (-36, 36):
            edge = frame[y - 18:y + 18, x + offset - 2:x + offset + 2]
            red, green, blue = np.moveaxis(edge, 2, 0)
            mask = (red >= 150) & (green < 105) & (blue < 110)
            if np.count_nonzero(mask) < mask.size * 0.42:
                return "?"
        return "Z"

    @staticmethod
    def identify_badge(frame, point: Point) -> str:
        """钻石为白色连通图形，上面宽而平，下部向中间收尖。"""
        if not _left_slot(frame, point):
            return "?"
        x, y = point.x, point.y
        badge = frame[y - 61:y - 34, x - 52:x - 22]
        white = cv2.inRange(badge, (160, 160, 160), (255, 255, 255))
        _, labels, stats, _ = cv2.connectedComponentsWithStats(white)
        for label, (left, top, width, height, area) in enumerate(stats[1:], start=1):
            if not (16 <= width <= 22 and 12 <= height <= 17 and 105 <= area <= 200):
                continue
            if abs(left + width / 2 - 14) > 3 or abs(top + height / 2 - 13) > 4:
                continue
            glyph = labels[top:top + height, left:left + width] == label
            # 比较外接轮廓的行宽，不要求内部三角镂空在阈值化后完全闭合。
            span = width - glyph.argmax(axis=1) - glyph[:, ::-1].argmax(axis=1)
            tip = np.flatnonzero(glyph[-1])
            if (span[:2].mean() >= width * 0.53
                    and span[3:8].max() >= width * 0.9
                    and span[-3:].mean() <= width * 0.42
                    and abs(tip.mean() - (width - 1) / 2) <= 2.5):
                return "贵重物品"
        return "?"


class _Screen:
    @staticmethod
    def read_area(ctx, frame, screen_name: str, area_name: str) -> str:
        if not _valid(frame) or screen_name != "贝果-仓库" or area_name not in _TEXT_AREAS:
            return ""
        x1, y1, x2, y2 = _TEXT_AREAS[area_name]
        parts = ctx.ocr_service.get_ocr_result_list(frame[y1:y2, x1:x2].copy())
        if not parts or not all(float(m.confidence) >= 0.85 for m in parts):
            return ""
        return "".join(m.data or "" for m in sorted(parts, key=lambda m: m.x))

    @staticmethod
    def parse_capacity_pair(text: str) -> tuple[int, int] | None:
        cleaned = "".join(unicodedata.normalize("NFKC", text or "").split())
        match = re.fullmatch(r"(?:全部)?\(?([0-9]{1,4})/([0-9]{1,4})\)?", cleaned)
        if not match:
            return None
        used, limit = map(int, match.groups())
        return (used, limit) if 0 <= used <= limit and limit > 0 else None


def _occupied(frame) -> tuple[int, ...] | None:
    """空格为暗色，装有物品的格子有明显亮色区域。画面不清时不判空。"""
    if not _valid(frame):
        return None
    result = []
    for i, point in enumerate(_POINTS):
        x, y = point.x, point.y
        interior = frame[y - 38:y + 17, x - 39:x + 39].max(axis=2)
        light = np.mean(interior > 80)
        if light >= 0.25:
            result.append(i)
        elif light > 0.05 or np.median(interior) < 6:
            return None
    return tuple(result)


def services():
    """返回仓库预筛所需的只读服务，无插件导入、模板加载或界面操作。"""
    return SimpleNamespace(points=_POINTS, vision=_Vision, screen=_Screen, occupied=_occupied)
