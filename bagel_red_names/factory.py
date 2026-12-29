from one_dragon.base.operation.application.application_config import ApplicationConfig
from one_dragon.base.operation.application.application_factory import ApplicationFactory
from one_dragon.base.operation.application_base import Application
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.log_utils import log

from . import const
from .integration import Integration


class _SelfCheck(Application):
    def __init__(self, ctx, integration):
        super().__init__(ctx=ctx, app_id=const.APP_ID, op_name=const.APP_NAME,
                         need_check_game_win=False, use_factory_run_record=False)
        self._integration = integration

    @operation_node(name="检查贝果通知接入", is_start_node=True,
                    screenshot_before_round=False, node_max_retry_times=0, mute=True)
    def check(self):
        try:
            from .recognition import catalog_size
            count = catalog_size()
            ready = self._integration.refresh()
            status = f"{self._integration.status}，OCR 可核对 {count} 个名称"
        except Exception as exc:
            ready = False
            status = f"自检失败，{exc}"
        (log.info if ready else log.warning)(f"{const.APP_NAME}：{status}")
        return self.round_success(status) if ready else self.round_fail(status)


class RedNamesFactory(ApplicationFactory):
    """工厂加载时接入贝果。用户手动运行只执行自检。"""

    def __init__(self, ctx):
        super().__init__(const)
        self.ctx = ctx
        self.integration = Integration(ctx)

    def create_application(self, instance_idx: int, group_id: str):
        return _SelfCheck(self.ctx, self.integration)

    def create_config(self, instance_idx: int, group_id: str):
        return ApplicationConfig(const.APP_ID, instance_idx, group_id)
