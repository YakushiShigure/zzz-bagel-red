"""贝果 1.2.2 联动回归。使用一条龙虚拟环境或设置 ZZZOD_ROOT。

仅运行真实的通知逻辑。跳过游戏应用构造器，用临时目录和两个 Mock 隔离配置及发送。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

OD = Path(os.environ.get("ZZZOD_ROOT", Path(sys.prefix).parent)).resolve()
sys.path[:0] = [str(OD / "src"), str(OD / "plugins")]
from one_dragon.utils import os_utils


class LinkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 即使 plugins 里已安装过旧版，也测试随本脚本分发的源码。
        source = next(p for p in Path(__file__).resolve().parents if (p / "bagel_red_names").is_dir())
        sys.path.insert(0, str(source))
        cls.addClassCleanup(sys.path.remove, str(source))
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        cls.addClassCleanup(os_utils.set_work_dir, getattr(os_utils, "_work_dir", None))
        os_utils.set_work_dir(cls.root)
        # Windows 下先关掉此处创建的文件日志，才能删除临时目录。
        logger = logging.getLogger("OneDragon")

        def close_test_log():
            for h in list(logger.handlers):
                if isinstance(h, logging.FileHandler) and cls.root in Path(h.baseFilename).parents:
                    logger.removeHandler(h)
                    h.close()

        cls.addClassCleanup(close_test_log)
        from bagel.factory import BagelApp
        from bagel import notify, stats
        from bagel.operation.deposit import BagelDeposit
        from bagel.operation.settle import BagelSettleWarehouse
        from one_dragon.base.operation.application_base import ApplicationEventId
        from one_dragon.base.operation.context_app_setting_refresh_event import ContextPluginRefreshEvent
        from bagel_red_names import const
        from bagel_red_names.integration import Integration
        from bagel_red_names.watchlist import WatchList

        cls.BagelApp, cls.notify, cls.stats = BagelApp, notify, stats
        cls.Integration, cls.WatchList, cls.plugin = Integration, WatchList, const.APP_ID
        cls.start = ApplicationEventId.APPLICATION_START.value
        cls.refresh = ContextPluginRefreshEvent.EVENT_ID
        cls.original = {
            (obj, attr): getattr(obj, attr)
            for obj, attr in (
                (BagelApp, "_notify_round"), (BagelApp, "_push_summary"),
                (BagelApp, "_settle_warehouse"), (BagelApp, "_finish_stats"),
                (BagelDeposit, "_warehouse_ready"), (BagelSettleWarehouse, "_warehouse_ready"),
                (notify, "round_text"),
            )
        }

    def setUp(self):
        self.listeners = {}
        self.plugins = {self.plugin: NS()}
        self.pool, self.push = Mock(), Mock()
        self.mode = "all"
        self.ctx = NS(
            current_instance_idx=1,
            get_plugin_data_dir=lambda key: self.root / self._testMethodName / key,
            factory_manager=NS(get_plugin_info=self.plugins.get),
            listen_event=lambda key, fn: self.listeners.setdefault(key, set()).add(fn),
            unlisten_event=lambda key, fn: self.listeners[key].discard(fn),
            run_context=NS(
                is_app_registered=self.plugins.__contains__, is_context_stop=False,
                is_app_need_notify=lambda key: True, notify_pool=NS(add=self.pool),
            ),
            notify_config=NS(
                title="离线测试", enable_notify=True, merge_error_immediate_notify=False,
                get_app_detail_mode=lambda key: self.mode,
                get_app_lifecycle_mode=lambda key: "finish_only",
            ),
            push_service=NS(push_async=self.push),
        )
        self.watch = self.WatchList(self.ctx)
        self.app = app = object.__new__(self.BagelApp)
        app.ctx, app.app_id = self.ctx, "bagel"
        app._round_spawn, app._round_settle_screenshot = None, object()
        app._stats = NS(progress_lines=lambda: ["成功 2 局", "调查收益 1000"])
        app.consecutive_failures, app.config = 0, NS(max_consecutive_failures=10)
        link = self.Integration(self.ctx)
        self.addCleanup(link.close)
        self.assertIs(self.BagelApp._notify_round, self.original[self.BagelApp, "_notify_round"])
        self.plugins["bagel"] = NS(factory_module="bagel.factory", version="1.2.2")
        self.emit(self.start, "bagel")
        self.assertIsNot(self.BagelApp._notify_round, self.original[self.BagelApp, "_notify_round"],
                         link.status)

    def emit(self, key, data=None):
        for fn in tuple(self.listeners[key]):
            fn(NS(data=data))

    def play(self, attempt, *rows, failed=False, outcome=None):
        r = self.stats.BagelRound(
            attempt, 0, income=500, seconds=3.2,
            items=[self.stats.BagelItemRecord("贵重物品", "Z", 7)],
            outcome=outcome or (self.stats.OUTCOME_FAILED if failed else self.stats.OUTCOME_SUCCESS),
        )
        r._brn_rows = rows
        self.last_round = r
        raw = self.original[self.notify, "round_text"](
            r, None, None, self.app._stats.progress_lines(), 0, 10,
        )
        self.app._notify_round(r, None)
        return raw

    def alert(self, names):
        # 严格比对参数，关注消息不能带截图或出现在通知池中。
        return call(title=self.ctx.notify_config.title, content=f"🎉 获得关注物品！\n\n{names}")

    def check_round(self, raw, names, hits=None, *, immediate=True):
        """对照真正的贝果文案逐行校验，除红色物品行外不得改变原文。"""
        self.pool.assert_called_once()
        detail = self.pool.call_args.kwargs["content"]
        red = [line for line in detail.splitlines() if line.startswith("红色物品：")]
        self.assertEqual(red, ["红色物品：" + names])

        def other_lines(text):
            return [line for line in text.splitlines() if not line.startswith("红色物品：")]

        self.assertEqual(other_lines(detail), other_lines(raw))
        image = self.app._round_settle_screenshot
        self.pool.assert_called_once_with(content=detail, image=image)
        expected = []
        if immediate:
            expected.append(call(title=self.ctx.notify_config.title, content=detail, image=image))
        if hits:
            expected.append(self.alert(hits))
        self.assertEqual(self.push.call_args_list, expected)
        self.pool.reset_mock()
        self.push.reset_mock()

    def test_miss_then_hit(self):
        self.watch.save(["辉瓷戒指"])
        self.check_round(self.play(1, "观测数据球"), "观测数据球")
        self.check_round(self.play(2, "观测数据球", "辉瓷戒指"), "观测数据球 / 辉瓷戒指", "辉瓷戒指")
        self.check_round(self.play(3), "无")

    def test_native_watch_suppresses_extra_alert(self):
        self.watch.save(["辉瓷戒指"])
        self.app.config.read_red_names = True
        with patch.object(self.BagelApp, "_notify_watched_red_names", create=True):
            self.check_round(self.play(1, "辉瓷戒指"), "辉瓷戒指")

    def test_watch_failure_keeps_original_and_next_round(self):
        self.watch.save(["辉瓷戒指"])
        self.push.side_effect = [None, RuntimeError("模拟关注推送接口异常")]
        with self.assertLogs("OneDragon", level="WARNING"):
            first = self.play(1, "辉瓷戒指")
        self.check_round(first, "辉瓷戒指", "辉瓷戒指")
        self.push.side_effect = None
        self.check_round(self.play(2, "辉瓷戒指"), "辉瓷戒指", "辉瓷戒指")

    def test_live_watch_and_repeats(self):
        raw = self.play(1, "辉瓷戒指")
        self.assertIn("红色物品：", raw)
        self.check_round(raw, "辉瓷戒指")
        self.watch.save(["辉瓷戒指", "观测数据球"])
        raw = self.play(2, "观测数据球", "挂饰「蝉」", "辉瓷戒指", "辉瓷戒指")
        self.check_round(raw, "观测数据球 / 挂饰「蝉」 / 辉瓷戒指 / 辉瓷戒指",
                         "观测数据球 / 辉瓷戒指 / 辉瓷戒指")
        self.check_round(self.play(3, "辉瓷戒指", failed=True), "辉瓷戒指", "辉瓷戒指")
        self.watch.save(["观测数据球"])
        self.check_round(self.play(4, "辉瓷戒指", "未识别"), "辉瓷戒指 / 未识别")
        self.watch.save([])
        self.check_round(self.play(5, "观测数据球"), "观测数据球")
        self.app._push_summary("任务结束")
        self.push.assert_called_once()
        self.assertEqual(self.push.call_args.kwargs["content"].splitlines()[-1],
                         "关注物品：观测数据球 / 辉瓷戒指 / 辉瓷戒指 / 辉瓷戒指")

    def test_repeat_callback_only_alerts_once_per_round(self):
        self.watch.save(["辉瓷戒指"])
        first = self.play(1, "辉瓷戒指")
        self.check_round(first, "辉瓷戒指", "辉瓷戒指")
        self.app._notify_round(self.last_round, None)
        self.check_round(first, "辉瓷戒指")
        self.check_round(self.play(2, "辉瓷戒指"), "辉瓷戒指", "辉瓷戒指")
        self.app._push_summary("成功 2 局\n红色物品：贵重物品×14")
        self.push.assert_called_once()
        self.assertEqual(self.push.call_args.kwargs["content"].splitlines()[1:],
                         ["成功 2 局", "红色物品：辉瓷戒指 / 辉瓷戒指", "关注物品：辉瓷戒指 / 辉瓷戒指"])

    def test_merge_and_summary(self):
        self.watch.save(["辉瓷戒指"])
        self.mode = "merge"
        self.check_round(self.play(1, "黄玉"), "黄玉", immediate=False)
        self.check_round(self.play(2, "辉瓷戒指"), "辉瓷戒指", "辉瓷戒指", immediate=False)
        self.app._push_summary("成功 2 局\n红色物品：贵重物品×14\n调查收益 1000")
        self.push.assert_not_called()
        self.pool.assert_called_once()
        self.assertEqual(self.pool.call_args.kwargs["content"].splitlines()[1:],
                         ["成功 2 局", "红色物品：黄玉 / 辉瓷戒指", "关注物品：辉瓷戒指", "调查收益 1000"])

    def test_merge_error_immediate(self):
        self.watch.save(["辉瓷戒指"])
        self.mode = "merge"
        self.ctx.notify_config.merge_error_immediate_notify = True
        self.check_round(self.play(1, "辉瓷戒指", failed=True), "辉瓷戒指", "辉瓷戒指")

    def test_summary_only(self):
        self.mode = "off"
        self.watch.save(["辉瓷戒指"])
        self.play(1, "辉瓷戒指")
        totals = self.stats.BagelRunStats()
        totals.finished_rounds = 1
        totals.outcome_counts[self.stats.OUTCOME_SUCCESS] = 1
        totals.total_income = 500
        lines = totals.summary_lines(rally=False)
        self.assertTrue(lines[-1].startswith("红色物品："))
        self.app._push_summary("\n".join(lines))
        self.pool.assert_not_called()
        self.push.assert_called_once()
        self.assertEqual(self.push.call_args.kwargs["content"].splitlines()[1:],
                         lines[:-1] + ["红色物品：辉瓷戒指", "关注物品：辉瓷戒指"])

    def test_manual_stop_and_next_task(self):
        """只开结束通知。停止时保留已读的未结算局，下一任务从空记录开始。"""
        self.mode = "off"
        app = self.app
        app.config.mode, app.config.map_name, app.config.run_difficulty = "run", "黑水基地", "高危"
        app._is_rally = lambda: False
        app._buy_pending, app._time_limit_stop_note, app.success_rounds = {}, None, 1
        self.watch.save(["黄玉", "辉瓷戒指"])
        app._stats = self.stats.BagelRunStats()
        app._stats.start_round(1)
        app._stats.current._brn_rows = ("黄玉",)
        app._stats.current.outcome = self.stats.OUTCOME_SUCCESS
        app._notify_round(app._stats.finish_round(), None)
        app._stats.start_round(2)
        app._stats.current._brn_rows = ("未识别", "辉瓷戒指", "黄玉")
        self.ctx.run_context.is_context_stop = True
        app._finish_stats(NS(success=False, status="手动停止"))
        self.push.assert_called_once()
        summary = self.push.call_args.kwargs["content"]
        self.assertIn("已停止：手动停止", summary)
        self.assertEqual(summary.splitlines()[-2:], [
            "红色物品：黄玉 / 未识别 / 辉瓷戒指 / 黄玉", "关注物品：黄玉 / 辉瓷戒指 / 黄玉",
        ])

        self.ctx.run_context.is_context_stop = False
        for watch in (["黄玉"], []):
            with self.subTest(watch=watch):
                self.push.reset_mock()
                self.watch.save(watch)
                app._stats = self.stats.BagelRunStats()
                app._stats.start_round(1)
                app._stats.current._brn_rows = ("辉瓷戒指",)
                app._stats.current.outcome = self.stats.OUTCOME_SUCCESS
                app._notify_round(app._stats.finish_round(), None)
                app._finish_stats(NS(success=True, status="正常结束"))
                self.push.assert_called_once()
                summary = self.push.call_args.kwargs["content"]
                self.assertIn("结束原因：正常结束", summary)
                self.assertEqual(summary.splitlines()[-2:], ["红色物品：辉瓷戒指", "关注物品：无"])
        self.pool.assert_not_called()

    def test_notify_switches(self):
        self.watch.save(["辉瓷戒指"])
        self.mode = "off"
        self.play(1, "辉瓷戒指")
        self.mode = "error_only"
        self.play(2, "辉瓷戒指")
        self.push.assert_not_called()
        self.pool.assert_not_called()
        failed = self.play(3, "辉瓷戒指", failed=True)
        self.check_round(failed, "辉瓷戒指", "辉瓷戒指")
        self.ctx.notify_config.enable_notify = False
        self.play(4, "辉瓷戒指", failed=True)
        self.app._push_summary("关闭总开关")
        self.push.assert_not_called()
        self.pool.assert_not_called()

    def test_stopped_or_unsupported_no_alert(self):
        self.watch.save(["辉瓷戒指"])
        self.play(1, "辉瓷戒指", outcome=self.stats.OUTCOME_UNFINISHED)
        self.play(2, "辉瓷戒指", outcome=self.stats.OUTCOME_UNSUPPORTED)
        self.ctx.run_context.is_context_stop = True
        self.play(3, "辉瓷戒指")
        self.ctx.run_context.is_context_stop = False
        self.ctx.run_context.is_app_need_notify = lambda key: False
        self.play(4, "辉瓷戒指")
        self.push.assert_not_called()
        self.pool.assert_not_called()

    def test_real_round_finish_and_native_compatibility(self):
        """真实调用 1.2.2 的结算入口和收尾。拦截仓库操作，模拟 #276 的读名结果。"""
        from bagel import app as module
        from bagel_red_names import warehouse
        self.watch.save(["辉瓷戒指"])
        app = self.app
        app._stats = self.stats.BagelRunStats()
        app.config.sell_mode = "single"
        app.config.auto_clean_warehouse = False
        app._record_auction_settlement = Mock()
        events = []
        result = NS(success=True, data={}, status="done")
        def fake_read(target):
            events.append("read")
            target._stats.current._brn_rows = ("辉瓷戒指", "黄玉", "辉瓷戒指")
        def fake_operation():
            events.append("run")
            if app.config.read_red_names:
                app._stats.current.red_names = ("辉瓷戒指", "黄玉")
            return result
        with (patch.object(warehouse, "inspect_warehouse", side_effect=fake_read) as read,
              patch.object(module, "BagelSettleWarehouse") as op):
            op.return_value.execute.side_effect = fake_operation
            op.return_value.pre_deposit_screenshot = None
            for i, native in enumerate((False, True, False), 1):
                if i == 3:
                    self.watch.save([])
                app.config.read_red_names = native
                app._stats.start_round(i)
                app._stats.current.income = 13
                app._stats.current.outcome = self.stats.OUTCOME_SUCCESS
                self.assertIs(app._settle_warehouse(), result)
                finished = app._stats.finish_round()
                app._notify_round(finished, None)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(events, ["read", "run", "run", "read", "run"])
            self.assertEqual(op.return_value.execute.call_count, 3)
        first, second, third = self.pool.call_args_list
        self.assertIn("红色物品：辉瓷戒指 / 黄玉 / 辉瓷戒指", first.kwargs["content"])
        self.assertIn("红色物品：辉瓷戒指 / 黄玉", second.kwargs["content"])
        self.assertIn("红色物品：辉瓷戒指 / 黄玉 / 辉瓷戒指", third.kwargs["content"])
        self.assertEqual(self.push.call_args_list, [
            call(title=self.ctx.notify_config.title, **first.kwargs), self.alert("辉瓷戒指 / 辉瓷戒指"),
            call(title=self.ctx.notify_config.title, **second.kwargs), self.alert("辉瓷戒指"),
            call(title=self.ctx.notify_config.title, **third.kwargs),
        ])

    def test_open_card_stops_before_deposit_and_preserves_name(self):
        from bagel import app as module
        from bagel_red_names import warehouse
        app = self.app
        app._stats = self.stats.BagelRunStats()
        app._stats.start_round(1)
        app.config.mode = "run"
        app.config.map_name = "黑水基地"
        app.config.run_difficulty = "高危"
        app._buy_pending = False
        app._is_rally = lambda: False
        self.watch.save(["邦哥大（象牙白）"])
        def blocked(target):
            target._stats.current._brn_rows = ("邦哥大（象牙白）",)
            target._stats.current._brn_blocked = True
        with (patch.object(warehouse, "inspect_warehouse", side_effect=blocked),
              patch.object(module, "BagelSettleWarehouse") as op):
            result = app._settle_warehouse()
            op.assert_not_called()
            self.assertFalse(result.success)
            app._finish_stats(result)
            app._finish_stats(result)
        self.push.assert_called_once()
        summary = self.push.call_args.kwargs["content"]
        self.assertIn("已停止", summary)
        self.assertIn("红色物品：邦哥大（象牙白）", summary)
        self.assertIn("关注物品：邦哥大（象牙白）", summary)
        self.assertNotIn("获得关注物品", summary)
        self.pool.assert_not_called()

    def test_refresh_and_uninstall(self):
        self.watch.save(["辉瓷戒指"])
        hook = self.BagelApp._notify_round
        self.emit(self.refresh)
        self.emit(self.start, "bagel")
        self.assertIs(self.BagelApp._notify_round, hook)
        del self.plugins[self.plugin]
        self.emit(self.refresh)
        self.assertFalse(any(self.listeners.values()))
        for (obj, attr), original in self.original.items():
            self.assertIs(getattr(obj, attr), original, attr)
        raw = self.play(1, "辉瓷戒指")
        self.assertEqual(self.push.call_args.kwargs["content"], raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
