"""同一份逐局读数用于红色物品明细、单局关注提醒和任务汇总。"""

from __future__ import annotations

from dataclasses import dataclass

from .names import NAMES

TARGET = ("贵重物品", "Z")
UNKNOWN = "未识别"
_VALID = frozenset(NAMES)


@dataclass(frozen=True)
class RoundItems:
    rows: tuple[str, ...]
    watched: tuple[str, ...]


def format_names(rows) -> str:
    return " / ".join(rows) or "无"


def watched_rows(rows, watch) -> tuple[str, ...]:
    """按格位顺序保留每件命中物品，未识别项永不命中。"""
    allowed = _VALID.intersection(watch)
    return tuple(n for n in rows if n in allowed)


def watch_message(rows, watch) -> str:
    return alert_text(watched_rows(rows, watch))


def alert_text(hits) -> str:
    return "🎉 获得关注物品！\n\n" + format_names(hits) if hits else ""


def round_message(text: str, rows, *, watched=None) -> str:
    if rows is None:
        return text
    label = "红色物品：" + format_names(rows)
    lines = text.split("\n")
    if watched is not None:
        lines = [s for s in lines if not s.lstrip().startswith(("关注物品：", "关注物品:"))]
    for idx, line in enumerate(lines):
        if line.lstrip().startswith(("红色物品：", "红色物品:")):
            lines[idx] = label
            break
    else:
        idx = next((i for i, line in enumerate(lines)
                    if line.startswith(("连续失败 ", "分图统计", "本次任务："))), len(lines))
        lines.insert(idx, label)
    if watched is not None:
        lines.insert(idx + 1, "关注物品：" + format_names(watched))
    return "\n".join(lines)


def remember(stats, finished, watch) -> RoundItems | None:
    """按本局收尾时的名单记录命中。后续修改名单、重复回调都不改写历史。"""
    if finished is None:
        return None
    if not hasattr(stats, "_brn_rounds"):
        stats._brn_rounds = {}
    rounds = stats._brn_rounds
    if finished.attempt in rounds:
        return rounds[finished.attempt]
    rows = getattr(finished, "red_names", None)
    if rows is None:
        rows = getattr(finished, "_brn_rows", None)
    if rows is None:
        rows = tuple(UNKNOWN for item in getattr(finished, "items", ())
                     if (item.item_type, item.quality) == TARGET)
    rows = tuple(n if n in _VALID else UNKNOWN for n in rows)
    items = RoundItems(rows, watched_rows(rows, watch))
    rounds[finished.attempt] = items
    return items


def summary_message(text: str, stats) -> str:
    rounds = getattr(stats, "_brn_rounds", None)
    if not rounds:
        return text
    items = [rounds[k] for k in sorted(rounds)]
    rows = (name for batch in items for name in batch.rows)
    watched = (name for batch in items for name in batch.watched)
    return round_message(text, rows, watched=watched)
