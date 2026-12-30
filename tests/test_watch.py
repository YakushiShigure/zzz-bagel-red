"""独立模式的 UI、存储、名单与通知测试。需一条龙 Python，不需要贝果计划。"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
OD = Path(os.environ.get("ZZZOD_ROOT", Path(sys.prefix).parent)).resolve()
HERE = Path(__file__).resolve().parent
ROOT = next(p for p in (HERE, HERE.parent) if (p / "bagel_red_names").is_dir())
sys.path[:0] = [str(ROOT), str(OD / "src")]

from one_dragon.utils import os_utils
SANDBOX = TemporaryDirectory()
os_utils.set_work_dir(SANDBOX.name)

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFontDatabase, QFont

from bagel_red_names import const, warehouse
from bagel_red_names.details import format_names, round_message, watch_message, UNKNOWN
from bagel_red_names.factory import WatchApplication
from bagel_red_names.names import NAMES, search_names
from bagel_red_names.recognition import catalog_size
from bagel_red_names.setting_interface import WatchSettingInterface
from bagel_red_names.watchlist import WatchList

A, B, C = "纯金冰淇淋", "玩偶·仪玄布", "绒耳寒枝·叮铃踝环"
MSG = "红色物品：绒耳寒枝·叮铃踝环 / 纯金冰淇淋 / 纯金冰淇淋 / 玩偶·仪玄布"
ALERT = "🎉 获得关注物品！\n\n纯金冰淇淋 / 纯金冰淇淋 / 玩偶·仪玄布"
APP = QApplication.instance() or QApplication([])
if not QFontDatabase.hasFamily("Microsoft YaHei"):
    for face in ("msyh", "msyhbd"):
        QFontDatabase.addApplicationFont(f"C:/Windows/Fonts/{face}.ttc")
    APP.setFont(QFont("Microsoft YaHei", 10))


class WatchTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        work = patch.object(os_utils, "get_work_dir", return_value=temp.name)
        work.start()
        self.addCleanup(work.stop)
        self.ctx = NS(current_instance_idx=1, push_service=Mock(),
                      run_context=NS(is_context_running=True, notify_pool=Mock(),
                                     is_app_need_notify=lambda key: key == const.APP_ID),
                      notify_config=NS(enable_notify=True, title="test", get_app_detail_mode=lambda _: "all"))
        self.list = WatchList(self.ctx)

    def test_catalog(self):
        self.assertEqual((len(NAMES), len(set(NAMES)), catalog_size()), (86, 86, 86))
        self.assertFalse(any("高速" in n or "存盘" in n or "合成盘" in n for n in NAMES))
        self.assertEqual(search_names("仪 玄 布"), (B,))
        self.assertEqual(search_names("叮铃踝环"), (C,))
        self.assertEqual(search_names("玩偶仪玄布"), (B,))
        self.assertEqual(search_names(""), NAMES)
        self.assertEqual(len(search_names("玩偶")), 7)

    def test_legacy_and_empty(self):
        csv = self.base / "config/bagel_red_item_alert.csv"
        csv.parent.mkdir()
        for mode in ("known", "watch"):
            csv.write_text(f"mode,{mode}\n{A},1\n{B},2\n高速合成盘,1\n{A},1\n", encoding="utf-8-sig")
            self.assertEqual(self.list.read(), {A, B} if mode == "watch" else set())
        self.assertEqual(WatchList(self.ctx, 2).read(), set())
        self.list.save([])
        self.assertEqual(WatchList(self.ctx).read(), set())
        self.assertTrue(csv.is_file())

    def test_invalid_and_atomic_write(self):
        self.list.save([A])
        with self.assertRaises(ValueError):
            self.list.save([UNKNOWN])
        with patch("bagel_red_names.watchlist.os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.list.save([B])
        self.assertEqual(self.list.read(), {A})
        self.assertFalse(list(self.list.path.parent.glob("*.tmp")))
        self.list.path.write_text("invalid", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.list.read()

    def test_multiselect(self):
        page = WatchSettingInterface(self.ctx)
        self.addCleanup(page.close)
        page.resize(1040, 650)
        page.show()
        page.on_interface_shown()
        APP.processEvents()
        cols = page._cols
        page.boxes[A].click()
        page.search.setText("仪玄布")
        APP.processEvents()
        self.assertEqual([n for n, box in page.boxes.items() if box.isVisible()], [B])
        page.boxes[B].click()
        self.assertEqual(self.list.read(), {A, B})
        page.search.setText("高速合成盘")
        self.assertTrue(page.empty.isVisible())
        page.search.setText("玩偶")
        page.all_btn.click()
        self.assertEqual(self.list.read(), set(NAMES))
        page.none_btn.click()
        self.assertFalse(self.list.read())
        page.boxes[B].click()
        page.search.clear()
        page.resize(530, 410)
        for _ in range(4):
            APP.processEvents()
        self.assertLess(page._cols, cols)
        self.assertEqual(page.grid.count(), 86)
        self.assertGreater(page.scroll.verticalScrollBar().maximum(), 0)
        for box in page.boxes.values():
            self.assertGreaterEqual(box.width(), box.sizeHint().width() - 2)
        self.ctx.current_instance_idx = 2
        page.on_interface_shown()
        self.assertFalse(page.boxes[B].isChecked())
        page.boxes[C].click()
        self.assertEqual(self.list.read(), {B})
        self.assertEqual(WatchList(self.ctx).read(), {C})

    def test_flat_notice(self):
        self.assertEqual(format_names([A, UNKNOWN, A, "黄玉"]), "纯金冰淇淋 / 未识别 / 纯金冰淇淋 / 黄玉")
        self.assertEqual(watch_message(["红宝石戒指"], ["红宝石"]), "")
        self.assertEqual(watch_message([A, B], []), "")
        self.assertEqual(watch_message([UNKNOWN, "高速迷宫存盘"], [UNKNOWN, "高速迷宫存盘"]), "")
        self.assertEqual(watch_message([C, A, A, UNKNOWN, "黄玉", B], [B, A]), ALERT)
        self.assertEqual(round_message("局况\n红色物品：3", [C]), "局况\n红色物品：" + C)
        self.assertEqual(round_message("局况\n红色物品：3\n本次任务：3 局", [C,A,A,B]),
                         "局况\n"+MSG+"\n本次任务：3 局")
        self.assertIn("原因：测试", round_message("贝果 · 失败\n原因：测试", [A]))

    def test_standalone(self):
        app = WatchApplication(self.ctx)
        send = self.ctx.push_service.push_async
        with patch.object(warehouse, "inspect_manual", return_value=(C, A, A, B)) as scan:
            self.assertTrue(app.scan().is_success)
            scan.assert_called_once_with(self.ctx)
            send.assert_called_once_with(title="test", content=MSG)
            send.reset_mock()
            self.list.save([A, B])
            self.assertTrue(app.scan().is_success)
            self.assertEqual(send.call_args_list, [
                call(title="test", content=MSG),
                call(title="test", content=ALERT),
            ])
            send.reset_mock()
            self.ctx.notify_config.get_app_detail_mode = lambda _: "merge"
            self.assertTrue(app.scan().is_success)
            self.ctx.run_context.notify_pool.add.assert_called_once_with(content=MSG)
            send.assert_called_once_with(title="test", content=ALERT)
            send.reset_mock()
            for mode in ("off", "error_only"):
                self.ctx.notify_config.get_app_detail_mode = lambda _, value=mode: value
                self.assertTrue(app.scan().is_success)
            self.ctx.notify_config.get_app_detail_mode = lambda _: "all"
            self.ctx.notify_config.enable_notify = False
            self.assertTrue(app.scan().is_success)
            self.ctx.notify_config.enable_notify = True
            for rows, success in [(None, False), ((), True)]:
                scan.return_value = rows
                self.assertEqual(app.scan().is_success, success)
            send.assert_not_called()
            scan.return_value = ("黄玉",)
            self.assertTrue(app.scan().is_success)
            send.assert_called_once_with(title="test", content="红色物品：黄玉")
        self.assertNotIn("bagel", sys.modules)


if __name__ == "__main__":
    try:
        logging.disable(logging.CRITICAL)
        unittest.main(verbosity=2)
    finally:
        logging.shutdown()
        SANDBOX.cleanup()
