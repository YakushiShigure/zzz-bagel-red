"""贝果本局入仓前识别名称，结算后补充通知文本。通知条件、图片和发送均由贝果处理。"""

import sys
from contextvars import ContextVar
from functools import wraps
from inspect import signature
from threading import RLock

from one_dragon.base.operation.application_base import ApplicationEventId
from one_dragon.base.operation.context_app_setting_refresh_event import ContextPluginRefreshEvent
from one_dragon.utils.log_utils import log

from . import const

_OWNER = "_bagel_red_names_integration"
_COLLECTED = "_bagel_red_names_collected"
_START = ApplicationEventId.APPLICATION_START.value
_REFRESH = ContextPluginRefreshEvent.EVENT_ID


def _augment(formatter, obj, text):
    try:
        enriched = formatter(obj, text)
        if isinstance(enriched, str) and enriched.strip():
            return enriched
    except Exception as exc:
        log.warning(f"{const.APP_NAME}：保留原通知，{exc}")
    return text


class Integration:
    def __init__(self, ctx):
        self.ctx = ctx
        self._lock = RLock()
        self._changes = []
        self.status = "等待贝果计划加载"
        try:
            previous = getattr(ctx, _OWNER, None)
            if previous is not None:
                previous.close()
            setattr(ctx, _OWNER, self)
            ctx.listen_event(_REFRESH, self._on_refresh)
            ctx.listen_event(_START, self._on_start)
            self.refresh()
        except Exception as exc:
            self.status = f"无法接入当前一条龙，{exc}"
            log.warning(self.status)
            self.close()

    def _on_start(self, event):
        # 开发版与商店版可能在不同根目录，扫描时贝果可能排在本插件后面。
        if event.data == "bagel":
            self._on_refresh(event)

    def _on_refresh(self, event):
        if self._registered():
            self.refresh()
        else:
            self.close()

    def _registered(self):
        try:
            return (getattr(self.ctx, _OWNER, None) is self
                    and self.ctx.factory_manager.get_plugin_info(const.APP_ID) is not None
                    and self.ctx.run_context.is_app_registered(const.APP_ID))
        except Exception:
            return False

    def _active(self, app):
        return (getattr(app, "ctx", None) is self.ctx
                and getattr(app, "app_id", None) == "bagel" and self._registered())

    def _restore(self):
        for obj, name, original, wrapper in reversed(self._changes):
            if getattr(obj, name, None) is wrapper:
                setattr(obj, name, original)
        self._changes.clear()

    def close(self):
        with self._lock:
            if getattr(self.ctx, _OWNER, None) is self:
                delattr(self.ctx, _OWNER)
            self._restore()
            for key, listener in ((_START, self._on_start), (_REFRESH, self._on_refresh)):
                try:
                    self.ctx.unlisten_event(key, listener)
                except Exception as exc:
                    log.warning(f"{const.APP_NAME}：移除事件监听失败，{exc}")
            self.status = "接入已停用"

    def refresh(self):
        with self._lock:
            if getattr(self.ctx, _OWNER, None) is not self:
                return False
            try:
                info = self.ctx.factory_manager.get_plugin_info("bagel")
                if info is None:
                    self._restore()
                    self.status = "未找到贝果计划，请检查是否已安装并启用"
                    return False
                app_cls = sys.modules[info.factory_module].BagelApp
                if not self._changes or self._changes[0][0] is not app_cls:
                    self._restore()
                    self._attach(app_cls)
                self.status = f"已接入贝果计划 {info.version}"
                return True
            except Exception as exc:
                self._restore()
                self.status = f"接入失败，保留贝果原通知，{exc}"
                log.warning(f"{const.APP_NAME}：{self.status}")
                return False

    def _attach(self, app_cls):
        from .details import add_round, add_summary, collect
        app_module = sys.modules[app_cls.__module__]
        notify = app_module.notify
        original_warehouse = app_cls._settle_warehouse
        op = app_module.__package__ + ".operation."
        settle_cls = sys.modules[op + "settle"].BagelSettleWarehouse
        deposit_cls = sys.modules[op + "deposit"].BagelDeposit
        original_round = app_cls._notify_round
        original_text = notify.round_text
        original_finish = app_cls._finish_stats
        original_summary = app_cls._push_summary
        for func, names in (
            (original_round, ("self", "finished", "record")),
            (original_text, ("finished", "record")),
            (original_finish, ("self", "result")),
            (original_summary, ("self", "summary")),
            (original_warehouse, ("self", "finishing")),
        ):
            params = tuple(signature(func).parameters)
            if (params[:2] if func is original_text else params) != names:
                raise TypeError(f"贝果接口不兼容：{func.__name__}")

        scope = ContextVar("bagel_round", default=None)
        settling = ContextVar("bagel_pre_deposit", default=None)

        def remember(app, finished):
            try:
                if finished is not None and not getattr(finished, _COLLECTED, False):
                    setattr(finished, _COLLECTED, True)
                    collect(app, finished)
            except Exception as exc:
                log.warning(f"{const.APP_NAME}：本局采集失败，{exc}")

        @wraps(original_round)
        def notify_round(app, finished, record):
            enabled = self._active(app)
            if enabled:  # 在贝果检查节点通知开关之前采集，供仅开启汇总的用户使用。
                remember(app, finished)
            token = scope.set(finished if enabled else None)
            try:
                return original_round(app, finished, record)
            finally:
                scope.reset(token)

        @wraps(original_text)
        def round_text(finished, *args, **kwargs):
            text = original_text(finished, *args, **kwargs)
            if finished is not None and scope.get() is finished:
                return _augment(add_round, finished, text)
            return text

        @wraps(original_finish)
        def finish_stats(app, result):
            # 人工停止或异常退出时，贝果会直接从 finish_task 收尾，跳过 _notify_round。
            if self._active(app):
                remember(app, getattr(getattr(app, "_stats", None), "current", None))
            return original_finish(app, result)

        @wraps(original_summary)
        def push_summary(app, summary):
            if self._active(app):
                summary = _augment(add_summary, app, summary)
            return original_summary(app, summary)

        @wraps(original_warehouse)
        def settle_warehouse(app, finishing=False):
            enabled = self._active(app)
            if enabled:
                try:
                    from .warehouse import inspect_warehouse
                    inspect_warehouse(app)
                except Exception as exc:
                    log.warning(f"{const.APP_NAME}：跳过本次入仓识别，{exc}")
            token = settling.set(app if enabled else None)
            try:
                return original_warehouse(app, finishing=finishing)
            finally:
                settling.reset(token)

        def retry_after_notice(original):
            @wraps(original)
            def warehouse_ready(operation):
                ready = original(operation)
                app = settling.get()
                if not ready or app is None or operation.ctx is not app.ctx:
                    return ready
                current = app._stats.current
                if current is None or hasattr(current, "_brn_rows"):
                    return ready
                # 结算提示可能晚于退出操作出现。贝果自行关闭后，在首个可用页面补读一次。
                if getattr(current, "_brn_retried", False):
                    return ready
                current._brn_retried = True
                try:
                    from .warehouse import inspect_warehouse
                    inspect_warehouse(app)
                except Exception as exc:
                    log.warning(f"{const.APP_NAME}：补读未完成，{exc}")
                # 存在交互就让宿主先重新截屏，不能拿旧的入仓基线继续出售。
                return False if getattr(current, "_brn_interacted", False) else ready
            return warehouse_ready

        for target, name, wrapper in (
            (app_cls, "_notify_round", notify_round),
            (notify, "round_text", round_text),
            (app_cls, "_finish_stats", finish_stats),
            (app_cls, "_push_summary", push_summary),
            (app_cls, "_settle_warehouse", settle_warehouse),
            (settle_cls, "_warehouse_ready", retry_after_notice(settle_cls._warehouse_ready)),
            (deposit_cls, "_warehouse_ready", retry_after_notice(deposit_cls._warehouse_ready)),
        ):
            self._changes.append((target, name, wrapper.__wrapped__, wrapper))
            setattr(target, name, wrapper)
