"""离线测试。用一条龙虚拟环境的 Python 运行本文件，宿主路径由 ZZZOD_ROOT 指定。

默认从宿主 plugin_data/bagel/screenshots 读取历史图片，可用 ZZZOD_REPLAY_DIR
指定其他截图目录。--fast 只回放 BagelSettleWarehouse 及相邻截图，--synthetic
只跑内存构造的用例。需安装贝果计划，实际图片回放另需已有的 PP-OCRv6 模型。
常规历史回放只从截图判断页面与候选格，弹窗由模拟器提供。--detail 图片路径
单独回放「邦哥大（象牙白）」真实详情帧，模拟关闭状态和容量。无需游戏或通知。
"""
from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import patch

OD = Path(os.environ.get("ZZZOD_ROOT", Path(sys.prefix).parent)).expanduser().resolve()
WORK = Path(__file__).resolve().parent
PACKAGE_ROOT = next(p for p in (WORK, WORK.parent) if (p / "bagel_red_names").is_dir())
OUT = WORK / "replay"
OUT.mkdir(exist_ok=True)
if not (OD / "src/one_dragon").is_dir() or not (OD / "plugins/bagel").is_dir():
    raise RuntimeError("请设置 ZZZOD_ROOT 指向已安装贝果计划的一条龙根目录。")
sys.path[:0] = [str(PACKAGE_ROOT), str(OD / "src"), str(OD / "plugins")]

import cv2
import numpy as np
import yaml
from one_dragon.utils import os_utils

if "one_dragon.utils.log_utils" not in sys.modules:
    os_utils.set_work_dir(OUT)
if __name__ == "__main__":
    logging.disable(logging.CRITICAL)

from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.matcher.ocr.ocr_service import OcrService
from one_dragon.base.matcher.ocr.onnx_ocr_matcher import OnnxOcrMatcher
from onnxocr.onnx_paddleocr import ONNXPaddleOcr
from bagel.vision import slots, item_vision, screen
from bagel_red_names import warehouse as w
from bagel_red_names import recognition as rec
from bagel_red_names import manual_vision
from bagel_red_names.names import NAMES, name_key

HISTORY = Path(os.environ.get("ZZZOD_REPLAY_DIR", OD / "plugin_data/bagel/screenshots"))


def local_ocr():
    """Use local files directly. Never invoke a model downloader."""
    model = OD / "assets/models/onnx_ocr/ppocrv6"
    for filename in ("cls.onnx", "rec.onnx", "det.onnx", "simfang.ttf", "ppocrv6_dict.txt"):
        if not (model / filename).is_file():
            raise FileNotFoundError(model / filename)
    with patch.object(os_utils, "get_path_under_work_dir", lambda *a: str(OD.joinpath(*a))):
        matcher = OnnxOcrMatcher()
        matcher._model = ONNXPaddleOcr(**matcher._ocr_param.to_dict())
    return OcrService(matcher)


def make_context(*, synthetic=False):
    """Build a local CPU-only OCR service + read-only warehouse area provider."""
    data = yaml.safe_load((OD / "plugins/bagel/screen_info/bagel_warehouse.yml").read_text("utf-8-sig"))
    areas = {
        a["area_name"]: NS(pc_rect=Rect(*a["pc_rect"]), color_range=a.get("color_range"))
        for a in data["area_list"]
    }
    return NS(
        ocr_service=SyntheticOcr(areas) if synthetic else local_ocr(),
        current_instance_idx=1,
        screen_loader=NS(get_area=lambda key, name: areas[name] if key == "贝果-仓库" else None),
        notify_config=NS(enable_notify=True, get_app_detail_mode=lambda _: "all",
                         get_app_lifecycle_mode=lambda _: "off"),
        run_context=NS(is_context_running=True, is_app_need_notify=lambda _: True),
        get_plugin_data_dir=lambda _: OUT,
    )


def load(path):
    data = np.frombuffer(path.read_bytes(), np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB) if image is not None else None


def get_files(fast=False):
    files = sorted(HISTORY.glob("*.png"))
    if not fast:
        return files

    def time_id(path):
        stamp = path.stem.rsplit("_", 1)[-1]
        return int(stamp) if stamp.isdecimal() else None

    primary = [p for p in files if p.name.startswith("BagelSettleWarehouse_")]
    times = [time_id(p) for p in primary if time_id(p) is not None]
    return primary + [p for p in files if p.name.startswith("BagelApp_") and time_id(p)
                      and any(abs(time_id(p) - t) <= 1500 for t in times)]


def replay_history(ctx, *, fast=False):
    """Real page classification for every file; simulate popups on warehouse frames."""
    svc = NS(points=slots.WAREHOUSE_SAFE_CENTERS, vision=item_vision, screen=screen)
    manual = manual_vision.services()
    observations = []
    files = get_files(fast)
    unsupported = 0
    for path in files:
        rgb = load(path)
        if rgb is None or rgb.shape != (1080, 1920, 3):
            unsupported += 1
            continue
        if not w._idle(ctx, svc, rgb):
            # Independent mode must not click anything on an unrelated screen.
            check_manual(ctx, rgb, None, [], allowed=())
            continue
        points = w._left_slots(svc, rgb)
        assert all(p.x < 850 for p in points)
        if rec.selection_hits(rgb, points):
            unsupported += 1
            continue
        targets = w._targets(svc, rgb, points)
        expected_points = [points[i].tuple() for i in targets]
        assert w._idle(ctx, manual, rgb), "Manual OCR did not confirm this warehouse"
        manual_points = w._left_slots(manual, rgb)
        actual_points = [manual_points[i].tuple() for i in w._targets(manual, rgb, manual_points)]
        assert expected_points == actual_points, (expected_points, actual_points)
        names = tuple(NAMES[i % len(NAMES)] for i in range(len(targets)))
        expected_clicks = [p for xy in expected_points for p in [xy, (800, 898)]]
        check_manual(ctx, rgb, names, expected_clicks, allowed=expected_points)
        observations.append(targets)
        print(f"Warehouse #{len(observations)}: Z valuable slots (1-based) "
              f"{tuple(i+1 for i in targets)}, independent mode matched.")
    print(f"History: {len(files)} files; idle warehouse {len(observations)}; "
          f"non-idle rejected {len(files)-len(observations)-unsupported}; "
          f"unsupported {unsupported}; target frames {sum(bool(ids) for ids in observations)}")
    if not observations:
        print("No usable settlement frames; only synthetic tests are conclusive.")


class Playback:
    """Mock single-target controller with no native or desktop access."""
    background_mode = False
    is_game_window_ready = True
    game_win = NS(is_win_active=True)
    opened = False
    timestamp = 0

    def __init__(self, original, *, allowed=((475, 897), (579, 897)),
                 stale=False, wrong_focus=False, page_changed=False,
                 lose_focus=False, fail_closes=0, rebound=False, detail=None,
                 border=(252, 222, 21)):
        self.allowed = allowed
        self.base = original
        self.stale = stale
        self.game_win = NS(is_win_active=True)
        self.lose_focus = lose_focus
        self.fail_closes = fail_closes
        self.rebound = rebound
        self.closed_frames = 0
        self.history = []
        self.detail = detail
        self.border = border
        self.card = original.copy()
        # In-memory test pattern only: real framing guards, no OCR text embedded.
        self.card[244:390, 902:1299] = [200, 32, 32]
        self.wrong_focus = wrong_focus
        if page_changed:
            self.card[990:1060, 190:445] = 0
        self.empty_card = self.card.copy()

    def highlight(self, point):
        if self.detail is not None:
            self.card = self.detail
            return
        self.card = self.empty_card.copy()
        if self.wrong_focus:
            point = slots.WAREHOUSE_SAFE_CENTERS[1]
        x, y = point.x, point.y
        cv2.rectangle(self.card, (x - 51, y - 60), (x + 50, y + 59), self.border, 6)

    def screenshot(self):
        if not self.stale or not self.timestamp:
            self.timestamp += 1
        if self.history and not self.opened:
            # A single clean frame followed by a reappearing card is not a safe return.
            if self.rebound and self.closed_frames == 1:
                self.opened = True
                self.rebound = False
            else:
                self.closed_frames += 1
        return self.timestamp, self.card if self.opened else self.base

    def click(self, point, **kwargs):
        self.history.append(point.tuple())
        if self.opened:
            assert point.tuple() == (800, 898), self.history
            self.opened = self.fail_closes > 0
            self.fail_closes = max(0, self.fail_closes - 1)
            self.closed_frames = 0
        else:
            assert point.tuple() in self.allowed, self.history
            self.highlight(point)
            self.opened = True
        assert self.game_win.is_win_active, "Click while inactive"
        if self.lose_focus:
            self.game_win.is_win_active = False
        return True


def match(text, confidence=0.995, x=2):
    return NS(data=text, confidence=confidence, x=x, y=1, h=20)


class SyntheticOcr:
    """Deterministic pre-settlement anchors for unit tests without personal data."""
    def __init__(self, areas):
        self.words = {key: ("全部(95/120)" if key == "仓库数量" else key)
                      for key in manual_vision._TEXT_AREAS}
        self.by_rect = {areas[key].pc_rect: self.words[key] for key in self.words}
        self.by_size = {(y2-y1, x2-x1): self.words[key]
                        for key, (x1, y1, x2, y2) in manual_vision._TEXT_AREAS.items()}

    def get_ocr_result_list(self, frame, *args, **kwargs):
        text = self.by_rect.get(kwargs.get("rect")) or self.by_size.get(frame.shape[:2])
        return [match(text)] if text else []


class PopupOcr:
    """Use genuine page OCR and inject only title/category OCR results."""
    def __init__(self, engine, *, reads, tag="贵重物品"):
        self.engine = engine
        self.reads = iter(reads)
        self.tag = tag

    def get_ocr_result_list(self, frame, *args, **kwargs):
        if frame.shape == (32, 130, 3):
            return [match(self.tag)]
        if frame.shape == (44, 258, 3):
            entry = next(self.reads, None)
            return [] if entry is None else [match(entry)]
        return self.engine.get_ocr_result_list(frame, *args, **kwargs)


class CapacityOcr:
    """Only replace the capacity text hidden under the real popup."""
    def __init__(self, ctx, *, unreadable=False):
        self.engine = ctx.ocr_service
        self.controller = ctx.controller
        self.rect = ctx.screen_loader.get_area("贝果-仓库", "仓库数量").pc_rect
        x1, y1, x2, y2 = manual_vision._TEXT_AREAS["仓库数量"]
        self.shape = (y2 - y1, x2 - x1, 3)
        self.unreadable = unreadable
        self.after_close = set()

    def get_ocr_result_list(self, frame, *args, **kwargs):
        if kwargs.get("rect") == self.rect or frame.shape == self.shape:
            if self.controller.opened:
                return []
            if self.controller.history:
                self.after_close.add(self.controller.timestamp)
                if self.unreadable:
                    return []
            return [match("全部(95/120)")]
        return self.engine.get_ocr_result_list(frame, *args, **kwargs)


def replay_detail(ctx, path):
    """Use the original detail pixels on every open frame. Simulate only the idle state."""
    card = load(path)
    assert card is not None and card.shape == (1080, 1920, 3)
    expected = "邦哥大（象牙白）"
    top = rec.card_top(card)
    assert top is not None
    trace = {}
    value = rec.read_card(ctx, card, top, trace=trace)
    assert "".join(part["文字"] for part in trace["类别"]) == "贵重物品", trace
    assert name_key("".join(part["文字"] for part in trace["名称"])) == name_key(expected), trace
    assert value == expected, trace
    print("Detail OCR:", trace)
    # In memory only. Keep the contents of the selected cell, the three visible
    # warehouse buttons and all other cells. Remove the card and slot outline.
    idle = card.copy()
    idle[top:890, 898:1307] = 24
    region = idle[832:962, 212:322]
    red, green, blue = np.moveaxis(region, 2, 0)
    region[(red > 95) & (green > 160) & (blue < 100)] = 24
    assert rec.card_top(idle) is None
    stats = type("MockStats", (), {"__module__": "bagel.stats"})()
    stats.current = NS(attempt=1)
    for manual in (False, True):
        svc = manual_vision.services() if manual else w._services(stats)
        points = w._left_slots(svc, idle)
        assert rec.selected(card, points) == 0
        assert not rec.selection_hits(idle, points)
        assert w._targets(svc, idle, points) == (0,)
        first = points[0].tuple()
        c = NS(**vars(ctx))
        c.controller = Playback(idle, allowed=[first], detail=card)
        c.ocr_service = CapacityOcr(c)
        with patch.object(w.time, "sleep"), patch.object(w.ReadTrace, "save", autospec=True) as save:
            if manual:
                del c.screen_loader
                result = w.inspect_manual(c)
            else:
                app = NS(ctx=c, _stats=stats)
                w.inspect_warehouse(app)
                w.inspect_warehouse(app)  # the same settlement must not replay the click
                assert not getattr(stats.current, "_brn_blocked", False)
                result = getattr(stats.current, "_brn_rows", None)
            assert result == (expected,), result
            save.assert_not_called()
        assert c.controller.history == [first, (800, 898)], c.controller.history
        assert not c.controller.opened and c.controller.closed_frames >= 2
        assert len(c.ocr_service.after_close) >= 2, "Capacity must be readable on two fresh frames"
    print("Detail: first slot, real OCR, one open + one close in each mode; "
          "simulated idle frames and capacity confirmed.")


def check_manual(ctx, image, expected, clicks, *, reads=None, tag="贵重物品", **opts):
    c = NS(**vars(ctx))
    c.controller = Playback(image, **opts)
    if reads is None:
        reads = [v for v in (expected or ()) for _ in range(2)]
    c.ocr_service = PopupOcr(ctx.ocr_service, reads=reads, tag=tag)
    # Independent operation must not call Bagel helpers or require push toggles.
    c.notify_config = NS(enable_notify=False)
    del c.screen_loader
    with patch.object(w, "_services", side_effect=AssertionError("Bagel service requested")), \
            patch.object(w.time, "sleep"), patch.object(w.ReadTrace, "save", autospec=True):
        result = w.inspect_manual(c)
    assert list(clicks) == c.controller.history, (clicks, c.controller.history)
    assert expected == result, (expected, result)


def synthetic_frame():
    # Construct a unit-test fixture in memory with an actual installed badge.
    image = np.full((1080, 1920, 3), 24, np.uint8)
    image[852:937, 435:515] = (220, 54, 46)
    badge = next(a for k, a in item_vision._badge_templates() if k == "贵重物品")
    image[837:837+badge.shape[0], 424:424+badge.shape[1]] = badge
    return image


def check_title_recheck(frame):
    """Weak exact names need a matching 2x read. Never replace a different item."""
    name = "邦哥大（象牙白）"
    for first, second, expected in (
        (match(name, .8929), match(name, .9692), name),
        (match(name, .8929), match("猎犬遗骸"), None),
        (match(name, .8929), match(name, .89), None),
        (match("象牙白", .8929), None, None),
        (match(name), None, name),
    ):
        shapes = []

        def read(crop):
            shapes.append(crop.shape[:2])
            if crop.shape[:2] == (32, 130):
                return [match("贵重物品")]
            if crop.shape[:2] == (44, 258):
                return [first]
            assert crop.shape[:2] == (88, 516) and second is not None
            original = frame[249:293, 913:1171]
            assert np.array_equal(crop, original.repeat(2, axis=0).repeat(2, axis=1))
            return [second]

        ctx = NS(ocr_service=NS(get_ocr_result_list=read))
        assert rec.read_card(ctx, frame, 244) == expected
        assert shapes == [(32, 130), (44, 258)] + ([(88, 516)] if second is not None else [])
    print("Same-frame title verification: 5 passed.")


def run_cases(ctx):
    base = synthetic_frame()
    stats_type = type("MockStats", (), {"__module__": "bagel.stats"})
    service = w._services(stats_type())
    item = "绒耳寒枝·叮铃踝环"
    ok = [(475, 897), (800, 898)]
    assert len(set(NAMES)) == rec.catalog_size() == 86
    for value in NAMES:
        assert rec.full_name([match(value)]) == value
    assert not any("存盘" in x for x in NAMES)
    assert not rec.full_name([match("高速迷宫存盘")])
    assert not rec.full_name([match(item, 0.89)])
    assert not rec.full_name([match("叮铃踝环")])
    assert rec.full_name([match("叮铃踝环", x=55), match("绒耳寒枝")]) == item
    assert rec.full_name([match("金摆件·布思考")]) == "金摆件·布思考"
    assert rec.full_name([match("金摆件·思考布")]) == "金摆件·思考布"
    print("Catalog: 86 exact matches + normalization, low confidence and ambiguity checks")
    pattern = Playback(base).card
    pattern[250:290:2, 930:1160:2] = 230
    check_title_recheck(pattern)

    # Arbitrary mock Z disk badge at the original Z item's location.
    disk = base.copy()
    badge = next(a for k, a in item_vision._badge_templates() if k == "迷宫存盘")
    disk[833:869, 419:459] = 0
    disk[839:839 + badge.shape[0], 425:425 + badge.shape[1]] = badge
    center = service.points[2]
    assert item_vision.identify_quality(disk, center) == "Z"
    assert item_vision.identify_badge(disk, center) == "迷宫存盘"
    assert not w._target(service, disk, center)
    right = disk.copy()
    right[284:412, 1064:1176] = base[833:961, 419:531]
    assert w._targets(service, right, w._left_slots(service, right)) == ()
    twin = base.copy()
    twin[833:961, 523:635] = base[833:961, 419:531]
    assert w._targets(service, twin, w._left_slots(service, twin)) == (2, 3)

    count = 0

    def check(label, reads=(), result=(), clicks=(), *, carried=False, blocked=None,
              category="贵重物品", original=base, trace=False, unsafe=False,
              no_capacity=False, **opts):
        nonlocal count
        c = NS(**vars(ctx))
        c.run_context = NS(**vars(ctx.run_context))
        c.notify_config = NS(**vars(ctx.notify_config))
        c.ocr_service = PopupOcr(ctx.ocr_service, reads=reads, tag=category)
        c.controller = Playback(original, **opts)
        if no_capacity:
            c.ocr_service = CapacityOcr(c, unreadable=True)
        if blocked == "foreground":
            c.controller.game_win.is_win_active = False
        elif blocked == "background":
            c.controller.background_mode = True
        elif blocked == "paused":
            c.run_context.is_context_running = False
        elif blocked == "notifications":
            c.notify_config.enable_notify = False
        elif blocked in ("detail", "lifecycle_only"):
            c.notify_config.get_app_detail_mode = lambda _: "off"
            if blocked == "lifecycle_only":
                c.notify_config.get_app_lifecycle_mode = lambda _: "all"
        s = stats_type()
        s.current = NS(attempt=1)
        app = NS(ctx=c, _stats=s)
        with patch.object(w.time, "sleep"), patch.object(w.ReadTrace, "save", autospec=True) as save:
            w.inspect_warehouse(app, carried=carried)
            if hasattr(s.current, "_brn_rows"):
                w.inspect_warehouse(app, carried=carried)
            actual = tuple(getattr(s.current, "_brn_rows", ()))
            assert list(clicks) == c.controller.history, (label, clicks, c.controller.history)
            assert actual == tuple(result), (label, actual, result)
            assert save.call_count == int(trace), (label, save.call_count)
            assert bool(getattr(s.current, "_brn_blocked", False)) == unsafe, label
            if clicks and not unsafe:
                assert not c.controller.opened and c.controller.closed_frames >= 2, label
            if no_capacity:
                assert c.ocr_service.after_close, label
        count += 1

    check("two consecutive reads", [item, item], [item], ok)
    check("two matching items in order", [item] * 4, [item, item], ok + [(579, 897), (800, 898)],
          original=twin)
    check("ignore transient read", ["纯金冰淇淋", item, item], [item], ok)
    check("retry once", [None, "猎犬遗骸", None, item, item], [item], ok * 2)
    check("unknown title", [None] * 6, [w.UNKNOWN], ok * 2, trace=True)
    check("never combine attempts", [None, None, item, item, None, None],
          [w.UNKNOWN], ok * 2, trace=True)
    check("excluded disk tag", [], [], ok, category="迷宫存盘")
    check("excluded disk title", ["高速迷宫存盘"] * 2, [], ok)
    check("excluded synthesis disk", ["高速合成盘"] * 2, [], ok)
    check("excluded disk badge", original=disk)
    check("ignore existing warehouse inventory", original=right)
    check("non-standard resolution", original=base[:720, :1280])
    check("blueprint", category="蓝图", clicks=ok)
    check("old carried item", carried=True)
    check("stale", stale=True)
    check("wrong slot", result=[w.UNKNOWN], clicks=ok[:1], wrong_focus=True, trace=True, unsafe=True)
    check("screen changed", result=[w.UNKNOWN], clicks=ok[:1], page_changed=True, trace=True, unsafe=True)
    check("focus lost", result=[w.UNKNOWN], clicks=ok[:1], lose_focus=True, trace=True, unsafe=True)
    twice = ok + [ok[-1]]
    check("missed first close", [item, item], [item], twice, fail_closes=1)
    check("one clean frame", [item, item], [item], twice, rebound=True)
    check("both closes missed", [item, item], [item, w.UNKNOWN], twice, original=twin,
          fail_closes=2, unsafe=True)
    check("capacity obscured", [item, item], [item], ok, no_capacity=True, unsafe=True)
    check("lifecycle only", [item, item], [item], ok, blocked="lifecycle_only")
    green = (145, 188, 0)
    check("animated green border", [item, item], [item], ok, border=green)
    preselected = base.copy()
    cv2.rectangle(preselected, (424, 837), (525, 956), (252, 222, 21), 6)
    check("existing selection", original=preselected)
    both = preselected.copy()
    cv2.rectangle(both, (528, 837), (629, 956), green, 6)
    assert rec.selection_hits(both, service.points) == (2, 3)
    assert rec.selected(both, service.points) is None
    check("multiple selections", original=both)
    broken = preselected.copy()
    broken[832:842, 429:520] = 0
    assert rec.selection_hits(broken, service.points) == ()
    for reason in ["foreground", "background", "paused", "notifications", "detail"]:
        check(reason, blocked=reason)
    print(f"Simulated automatic cases: {count} passed.")
    check_manual(ctx, base, (item,), ok)
    check_manual(ctx, twin, (item, item), ok + [(579, 897), (800, 898)])
    check_manual(ctx, disk, (), [])
    check_manual(ctx, right, (), [])
    check_manual(ctx, base, (), ok, tag="迷宫存盘", reads=[])
    check_manual(ctx, base, (), ok, reads=["高速迷宫存盘"] * 2)
    check_manual(ctx, base, (w.UNKNOWN,), ok * 2, reads=[])
    check_manual(ctx, base, (item,), ok * 2, reads=[None] * 3 + [item] * 2)
    check_manual(ctx, base, (w.UNKNOWN,), ok[:1], wrong_focus=True)
    check_manual(ctx, base, (w.UNKNOWN,), ok[:1], lose_focus=True)
    check_manual(ctx, base, None, [], stale=True)
    check_manual(ctx, preselected, None, [])
    check_manual(ctx, base[:720, :1280], None, [])
    print("Simulated independent cases: 13 passed. No live input or push notifications.")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请不要用 -O 运行本测试。")
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--synthetic", action="store_true", help="只运行模拟测试")
    group.add_argument("--fast", action="store_true", help="另回放结算及相邻截图")
    group.add_argument("--detail", type=Path, help="另回放指定的邦哥大（象牙白）详情截图")
    args = parser.parse_args()
    run_cases(make_context(synthetic=True))
    if args.detail is not None:
        replay_detail(make_context(), args.detail)
    elif not args.synthetic:
        if get_files(args.fast):
            replay_history(make_context(), fast=args.fast)
        else:
            print("No matching historical screenshots. Only synthetic checks ran.")
