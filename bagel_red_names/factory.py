"""单独运行只读一次结算仓库，自动联动通过独立的适配层接入。"""

from one_dragon.base.operation.application.application_config import ApplicationConfig
from one_dragon.base.operation.application.application_factory import ApplicationFactory
from one_dragon.base.operation.application_base import Application
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.log_utils import log

from . import const
from .details import UNKNOWN, format_names, watch_message
from .integration import Integration
from .watchlist import WatchList


def _notify(ctx, message, alert):
    cfg, run = ctx.notify_config, ctx.run_context
    if (not message or not run.is_context_running or not cfg.enable_notify
            or not run.is_app_need_notify(const.APP_ID)):
        return
    mode = cfg.get_app_detail_mode(const.APP_ID)
    if mode == "all":
        ctx.push_service.push_async(title=cfg.title, content=message)
    elif mode == "merge":
        run.notify_pool.add(content=message)
    else:
        return
    if alert:
        ctx.push_service.push_async(title=cfg.title, content=alert)


class WatchApplication(Application):
    def __init__(self, ctx):
        super().__init__(ctx=ctx, app_id=const.APP_ID, op_name=const.APP_NAME,
                         need_check_game_win=False, use_factory_run_record=False)

    @operation_node(name="识别入仓前的关注物品", is_start_node=True,
                    screenshot_before_round=False, node_max_retry_times=0, mute=True)
    def scan(self):
        from .warehouse import inspect_manual

        try:
            watch = WatchList(self.ctx).read()
            rows = inspect_manual(self.ctx)
        except Exception as exc:
            log.warning(f"{const.APP_NAME}：本次识别未完成，{exc}")
            return self.round_fail("请检查关注名单、截图与 OCR 服务")
        if rows is None:
            note = "请将游戏置于前台，停在入仓前的仓库页并关闭物品详情"
            log.warning(note)
            return self.round_fail(note)
        message = "红色物品：" + format_names(rows) if rows else ""
        if message:
            log.info(message)
            try:
                _notify(self.ctx, message, watch_message(rows, watch))
            except Exception as exc:
                log.warning(f"{const.APP_NAME}：发送提醒失败，{exc}")
                return self.round_fail("已读取红色物品，提醒发送失败")
        if UNKNOWN in rows:
            note = "部分候选物品未能确认，已跳过"
            log.warning(note)
            return self.round_fail(note)
        note = "本次识别完成" if message else "可见格内没有发现红色贵重物品"
        log.info(note)
        return self.round_success(note)


class RedNamesFactory(ApplicationFactory):
    def __init__(self, ctx):
        super().__init__(const)
        self.ctx = ctx
        self.integration = Integration(ctx)

    def create_application(self, instance_idx: int, group_id: str):
        return WatchApplication(self.ctx)

    def create_config(self, instance_idx: int, group_id: str):
        return ApplicationConfig(const.APP_ID, instance_idx, group_id)
