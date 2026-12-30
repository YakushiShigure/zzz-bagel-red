"""检查仅卖本局与批量出售两种模式共有的入仓前页面，不改贝果的物品判断和出售设置。"""

from __future__ import annotations

import sys
import time
from types import SimpleNamespace

import cv2
import numpy as np
from one_dragon.base.geometry.point import Point
from one_dragon.utils.log_utils import log

from .details import TARGET, UNKNOWN
from .diagnostics import ReadTrace
from .recognition import EXCLUDED, card_top, read_card, selected, selection_hits

_SHAPE = (1080, 1920, 3)
_SAFE = ((267, 897), (371, 897), (475, 897), (579, 897), (683, 897))
# 仓库与背包都有「安全箱」。用 F 放入仓库、ESC 返回研究站和未进入出售的底栏共同确认。
_ANCHORS = ((190, 990, 445, 1060), (1600, 991, 1855, 1060), (1080, 890, 1220, 950))


def _services(stats):
    root, _, module = type(stats).__module__.rpartition(".")
    if module != "stats":
        return None
    slots = sys.modules[root + ".vision.slots"]
    centers = slots.WAREHOUSE_SAFE_CENTERS
    if tuple((p.x, p.y) for p in centers) != _SAFE:
        return None
    return SimpleNamespace(
        points=centers, occupied=slots.safe_occupied_indices,
        vision=sys.modules[root + ".vision.item_vision"],
        screen=sys.modules[root + ".vision.screen"],
    )


def _enabled(ctx):
    cfg = ctx.notify_config
    return (cfg.enable_notify and ctx.run_context.is_app_need_notify("bagel")
            and (cfg.get_app_detail_mode("bagel") != "off"
                 or cfg.get_app_lifecycle_mode("bagel") != "off"))


def _ready(ctx, deadline):
    c = ctx.controller
    return (time.monotonic() < deadline and ctx.run_context.is_context_running
            and not c.background_mode and c.is_game_window_ready and c.game_win.is_win_active)


def _fresh(ctx, stamp, deadline):
    if not _ready(ctx, deadline):
        return None
    t, frame = ctx.controller.screenshot()
    if t <= stamp or getattr(frame, "shape", None) != _SHAPE or not _ready(ctx, deadline):
        return None
    return t, frame


def _capacity(ctx, svc, frame):
    text = svc.screen.read_area(ctx, frame, "贝果-仓库", "仓库数量")
    return svc.screen.parse_capacity_pair("".join(text.split()))


def _idle(ctx, svc, frame):
    def read(area):
        return "".join(svc.screen.read_area(ctx, frame, "贝果-仓库", area).split())

    return (card_top(frame) is None
            and "放入仓库" in read("放入仓库") and "批量出售" in read("批量出售")
            and "返回研究站" in read("返回研究站")
            and _capacity(ctx, svc, frame) is not None)


def _same_page(first, second, opened=False):
    for x, y, u, v in _ANCHORS:
        # 部分详情卡会覆盖仓库底栏的上缘。详情打开时仅检查两个底角。
        if opened and y == 890:
            continue
        diff = np.abs(first[y:v, x:u].astype(np.int16) - second[y:v, x:u])
        if float(diff.mean()) > 9:
            return False
    return True


def _left_slots(svc, frame):
    """固定的安全箱及左栏完整可见的携带格。仅检查边框，绝不扫描右侧旧库存。"""
    # 背包与撤离奖励共用滚动区，存在奖励时背包首行会下移。
    left = cv2.cvtColor(frame[164:787, 201:847], cv2.COLOR_RGB2GRAY)
    contours, _ = cv2.findContours(cv2.Canny(left, 25, 80), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    found = []
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if not (89 <= w <= 99 and 105 <= h <= 116):
            continue
        cx, cy = 201 + x + w//2, 164 + y + h//2
        col = min((267, 371, 475, 579, 683, 787), key=lambda n: abs(n-cx))
        if abs(col-cx) <= 4 and 217 <= cy <= 730:
            if not any(p.x == col and abs(p.y-cy) < 8 for p in found):
                found.append(Point(col, cy))
    return svc.points + tuple(sorted(found, key=lambda p: (round(p.y / 10), p.x)))


def _target(svc, frame, point):
    # 与原插件使用同一套红色底色、角标检测。蓝图、骸影（战术道具）在此排除。
    return (svc.vision.identify_quality(frame, point) == TARGET[1]
            and svc.vision.identify_badge(frame, point) == TARGET[0])


def _targets(svc, frame, points):
    return tuple(i for i, p in enumerate(points) if _target(svc, frame, p))


# 首次等待详情展开。第二次额外留出加载时间，不更改双帧与置信度门槛。
_OPEN_WAITS = (.45, .60)


def _observe(ctx, base, points, index, stamp, deadline, trace, attempt):
    previous = None
    for n in range(3):
        if n:
            time.sleep(.12)
        sample = _fresh(ctx, stamp, deadline)
        if sample is None:
            attempt["结果"] = "无新帧、暂停、失焦或超时"
            return stamp, None, False
        stamp, frame = sample
        if not _same_page(base, frame, opened=True):
            attempt["结果"] = "结算界面已变化"
            return stamp, None, False
        top, focus = card_top(frame), selected(frame, points)
        record = {"帧": n + 1, "截图时间": stamp, "卡片上沿": top,
                  "黄框坐标": points[focus].tuple() if focus is not None else None}
        attempt["读数"].append(record)
        trace.frame(frame, top, index, focus, record)
        if top is None or focus != index:
            record["原因"] = "未定位红色卡片" if top is None else "未确认目标黄框"
            previous = None
            continue
        try:
            name = read_card(ctx, frame, top, trace=record)
        except Exception as exc:
            record["原因"] = "OCR 异常"
            record["错误"] = str(exc)[:250]
            name = None
        if name and previous == name:
            attempt["结果"] = "排除" if name == EXCLUDED else "双帧一致"
            return stamp, name, True
        previous = name
    attempt["结果"] = "无连续两帧一致的有效读数"
    return stamp, None, True


def _restore(ctx, svc, base, points, index, stamp, deadline, attempt):
    """只关闭本次打开的详情。连续两帧恢复容量读数后，才允许继续入仓或出售。"""
    closes = 0
    clear_frames = 0
    for _ in range(8):
        sample = _fresh(ctx, stamp, deadline)
        if not sample:
            attempt["复核"] = "无法获得新帧"
            return None
        stamp, frame = sample
        if not _same_page(base, frame, opened=True):
            attempt["复核"] = "界面变化"
            return None
        top, hits = card_top(frame), selection_hits(frame, points)
        if hits and hits != (index,):
            attempt["复核"] = "选框与目标不符，停止点击"
            return None
        if (top is None and not hits and _same_page(base, frame)
                and _target(svc, frame, points[index]) and _capacity(ctx, svc, frame) is not None):
            clear_frames += 1
            if clear_frames >= 2 and _ready(ctx, deadline):
                attempt["复核"] = "已恢复"
                return sample
        else:
            clear_frames = 0
        if top is not None and hits == (index,) and closes < 2 and _ready(ctx, deadline):
            closes += 1
            attempt["关闭次数"] = closes
            if ctx.controller.click(Point(800, 898), press_time=.08) is not True:
                attempt["复核"] = "未能关闭详情"
                return None
            time.sleep(.5)
        else:
            time.sleep(.12)
    attempt["复核"] = "未连续确认详情关闭、格位恢复和仓库数量"
    return None


def _read_one(ctx, svc, sample, points, index, deadline, current, *, manual=False):
    """只对读名失败的格子重开一次。成功或明确排除的格子不再点击。"""
    stamp, base = sample
    trace = ReadTrace(current, points[index], index)
    name = None
    try:
        for turn, delay in enumerate(_OPEN_WAITS):
            if turn:
                # 再次核对仓库按钮、目标格和黄框。两次读取不共用候选名称。
                if not _idle(ctx, svc, sample[1]) or (not manual and not _enabled(ctx)):
                    trace.attempts[-1]["重试"] = "未确认空闲结算界面"
                    return False, None
                sample = _fresh(ctx, stamp, deadline)
                if (not sample or not _same_page(base, sample[1])
                        or card_top(sample[1]) is not None or selection_hits(sample[1], points)
                        or _targets(svc, sample[1], points) != _targets(svc, base, points)):
                    trace.attempts[-1]["重试"] = "格子或界面改变，取消重试"
                    return False, None
                stamp, base = sample
                log.info("贝果贵重物品：第 %s 次入场，%s 首次未识别，重新打开详情",
                         trace.round_no, trace.slot)
            if not _ready(ctx, deadline) or (not manual and not _enabled(ctx)):
                return False, None
            attempt = {"次数": turn + 1, "等待秒数": delay, "读数": []}
            trace.attempts.append(attempt)
            if ctx.controller.click(points[index], press_time=.08) is not True:
                attempt["结果"] = "未确认单击"
                return False, None
            try:
                time.sleep(delay)
                stamp, name, stable = _observe(ctx, base, points, index, stamp, deadline, trace, attempt)
            finally:
                # 恢复过程中即使截图或 OCR 抛错，也不能让宿主继续使用被遮挡的仓库页面。
                current._brn_blocked = True
                sample = _restore(ctx, svc, base, points, index, stamp, deadline + 2.5, attempt)
                if sample is not None:
                    current._brn_blocked = False
                else:
                    log.warning("贝果贵重物品：%s 详情恢复失败，%s", trace.slot, attempt["复核"])
            if not stable or sample is None:
                return False, name
            if name is not None:
                return True, name
            stamp = sample[0]
        return True, None
    except Exception as exc:
        if trace.attempts:
            trace.attempts[-1]["异常"] = str(exc)[:250]
        log.warning("贝果贵重物品：%s 读取中断，%s", trace.slot, exc)
        return False, name
    finally:
        if name is None and trace.attempts:
            trace.save(ctx)


def inspect_warehouse(app, *, carried=False):
    """读取入仓前左栏。失败局可能没有局内账本，识别不依赖该账本或本局成败。"""
    ctx, stats = app.ctx, app._stats
    current = stats.current
    if carried or current is None:
        return
    if hasattr(current, "_brn_rows"):
        return
    deadline = time.monotonic() + 10
    if not _enabled(ctx) or not _ready(ctx, deadline):
        return
    _scan(ctx, current, _services(stats), deadline)


def inspect_manual(ctx):
    """单次读当前结算页。None 表示页面无法确认，空元组表示没有目标格。"""
    from .manual_vision import services
    current = SimpleNamespace(attempt=1)
    _scan(ctx, current, services(), time.monotonic() + 10, manual=True)
    return getattr(current, "_brn_rows", None)


def _scan(ctx, current, svc, deadline, *, manual=False):
    sample = _fresh(ctx, 0, deadline)
    if not sample or not svc:
        return
    stamp, original = sample
    if not _idle(ctx, svc, original):
        log.info("贝果贵重物品：未确认入仓前主界面，跳过本次读取")
        return
    points = _left_slots(svc, original)
    if selection_hits(original, points):
        return
    pending = _targets(svc, original, points)
    # 为多格复点预留时间，保留宿主结算节点的超时余量。
    deadline += min(8, max(0, len(pending) - 2) * 2.5)
    if not pending and svc.occupied(original) is None:
        return
    second = _fresh(ctx, stamp, deadline)
    if (not second or not _same_page(original, second[1])
            or card_top(second[1]) is not None or selection_hits(second[1], points)
            or _targets(svc, second[1], points) != pending):
        return
    rows = [UNKNOWN] * len(pending)
    try:
        for j, i in enumerate(pending):
            if time.monotonic() > deadline - 1.3:
                break
            sample = _fresh(ctx, stamp, deadline)
            if not sample:
                break
            stamp, before = sample
            if (not _same_page(original, before) or card_top(before) is not None
                    or selection_hits(before, points) or pending != _targets(svc, before, points)):
                break
            current._brn_interacted = True
            ok, name = _read_one(ctx, svc, sample, points, i, deadline, current, manual=manual)
            if name:
                rows[j] = name
            log.info("贝果贵重物品：第 %s 次入场，%s，OCR %s", current.attempt, points[i].tuple(),
                     "已排除" if name == EXCLUDED else rows[j])
            if not ok:
                break
    finally:
        # 按入仓顺序保留每件，不做合并、排序或去重。死亡时也在同一处落账。
        current._brn_rows = tuple(name for name in rows if name != EXCLUDED)
