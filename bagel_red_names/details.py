"""只替换贝果通知中的红色物品行，保留成功、失败、收入和通知策略。"""

from __future__ import annotations

from .names import NAMES

TARGET = ("贵重物品", "Z")
UNKNOWN = "未识别"
LABEL = "红色物品："


def collect(app, finished) -> None:
    stats = app._stats
    if finished.attempt <= getattr(stats, "_brn_last_attempt", -1):
        return
    # 以入仓画面为准。即使死亡时 items 为空，完整扫描结果也会直接保留。
    rows = getattr(finished, "_brn_rows", None)
    if rows is None:
        # 若截图不可用，只用原账本的红色贵重物品补上未识别，不猜名称。
        rows = tuple(UNKNOWN for item in finished.items
                     if (item.item_type, item.quality) == TARGET)
    finished._brn_rows = tuple(name if name in NAMES else UNKNOWN for name in rows)
    if not hasattr(stats, "_brn_all"):
        stats._brn_all = []
    stats._brn_all.extend(finished._brn_rows)
    stats._brn_last_attempt = finished.attempt


def _line(text, rows):
    line = LABEL + ("/".join(rows) if rows else "无")
    result = []
    found = False
    for part in text.split("\n"):
        if part.startswith(("红色物品：", "红色物品:")):
            if not found:
                result.append(line)
            found = True
        else:
            result.append(part)
    if not found:
        idx = next((i for i, s in enumerate(result)
                    if s.startswith(("连续失败 ", "分图统计"))), len(result))
        result.insert(idx, line)
    return "\n".join(result)


def add_round(finished, text):
    return _line(text, getattr(finished, "_brn_rows", ()))


def add_summary(app, summary):
    return _line(summary, getattr(app._stats, "_brn_all", ()))
