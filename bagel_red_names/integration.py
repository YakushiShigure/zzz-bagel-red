"""贝果本局入仓前识别名称，结算后补充通知文本。保留贝果原结算，命中关注时另发纯文字提醒。"""

import sys
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from inspect import signature
from threading import RLock

from one_dragon.base.operation.application_base import ApplicationEventId
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.context_app_setting_refresh_event import ContextPluginRefreshEvent
from one_dragon.utils.log_utils import log

from . import const
from .details import RoundItems, alert_text, remember, round_message, summary_message
from .watchlist import WatchList

_OWNER = "_bagel_red_names_integration"
_START = ApplicationEventId.APPLICATION_START.value
_REFRESH = ContextPluginRefreshEvent.EVENT_ID


@dataclass
class _RoundNotice:
    finished: object
    items: RoundItems | None
    formatted: bool = False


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

    def _watch(self, app):
        if self._active(app):
            try:
                return WatchList(self.ctx).read()
            except Exception as exc:
                log.warning(f"{const.APP_NAME}：读取名单失败，保留原流程，{exc}")
        return frozenset()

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
                    self.status = "独立运行，未加载贝果计划"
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
        app_module = sys.modules[app_cls.__module__]
        notify = app_module.notify
        original_warehouse = app_cls._settle_warehouse
        op = app_module.__package__ + ".operation."
        settle_cls = sys.modules[op + "settle"].BagelSettleWarehouse
        deposit_cls = sys.modules[op + "deposit"].BagelDeposit
        original_round = app_cls._notify_round
        original_text = notify.round_text
        original_summary = app_cls._push_summary
        original_finish = app_cls._finish_stats
        for func, names in (
            (original_round, ("self", "finished", "record")),
            (original_text, ("finished", "record")),
            (original_summary, ("self", "summary")),
            (original_finish, ("self", "result")),
            (original_warehouse, ("self", "finishing")),
            (settle_cls._warehouse_ready, ("self",)),
            (deposit_cls._warehouse_ready, ("self",)),
        ):
            params = tuple(signature(func).parameters)
            if (params[:2] if func is original_text else params) != names:
                raise TypeError(f"贝果接口不兼容：{func.__name__}")

        scope = ContextVar("bagel_round", default=None)
        settling = ContextVar("bagel_pre_deposit", default=None)

        def capture(app, finished):
            if finished is None or not self._active(app):
                return None
            try:
                # 汇总独立于单局通知设置，也保留停止时已经读出的物品。
                return remember(app._stats, finished, self._watch(app))
            except Exception as exc:
                log.warning(f"{const.APP_NAME}：保存本局读数失败，{exc}")
                return None

        def send_watch(app, state):
            # 只有贝果通过本局通知检查、确实生成了原文才追加提醒。
            if not state.formatted or state.items is None or not self._active(app):
                return
            if app.ctx.run_context.is_context_stop or not app.ctx.notify_config.enable_notify:
                return
            if (getattr(app.config, "read_red_names", False) is True
                    and callable(getattr(app_cls, "_notify_watched_red_names", None))):
                return  # 原生关注版本负责推送，避免重复提醒。
            content = alert_text(state.items.watched)
            if not content:
                return
            attempt = state.finished.attempt
            with self._lock:
                stats = app._stats
                if not hasattr(stats, "_brn_alerted"):
                    stats._brn_alerted = set()
                if attempt in stats._brn_alerted:
                    return
                # 单独排队，不带截图，不放入合并池，任务摘要不再补发。
                app.ctx.push_service.push_async(title=app.ctx.notify_config.title, content=content)
                stats._brn_alerted.add(attempt)
            log.info("贝果贵重物品：第 %s 次入场，关注提醒已提交，%s", attempt, content.splitlines()[-1])

        @wraps(original_round)
        def notify_round(app, finished, record):
            state = _RoundNotice(finished, capture(app, finished))
            token = scope.set(state)
            try:
                result = original_round(app, finished, record)
            finally:
                scope.reset(token)
            try:
                send_watch(app, state)
            except Exception as exc:
                log.warning(f"{const.APP_NAME}：追加关注提醒失败，{exc}")
            return result

        @wraps(original_text)
        def round_text(finished, *args, **kwargs):
            text = original_text(finished, *args, **kwargs)
            state = scope.get()
            if state and state.finished is finished and state.items is not None:
                try:
                    message = round_message(text, state.items.rows)
                    state.formatted = True
                    return message
                except Exception as exc:
                    log.warning(f"{const.APP_NAME}：保留原通知，{exc}")
            return text

        @wraps(original_finish)
        def finish_stats(app, result):
            # 异常结束会跳过 _notify_round，从当前局取回已经读出的名称。
            capture(app, getattr(getattr(app, "_stats", None), "current", None))
            return original_finish(app, result)

        @wraps(original_summary)
        def push_summary(app, summary):
            if self._active(app) and isinstance(summary, str):
                try:
                    summary = summary_message(summary, app._stats)
                except Exception as exc:
                    log.warning(f"{const.APP_NAME}：保留原任务摘要，{exc}")
            return original_summary(app, summary)

        @wraps(original_warehouse)
        def settle_warehouse(app, finishing=False):
            # 贝果 #276 内置读名打开时，直接复用 BagelRound.red_names，避免重复点击。
            native = getattr(getattr(app, "config", None), "read_red_names", False) is True
            enabled = not native and self._active(app)
            if enabled:
                try:
                    from .warehouse import inspect_warehouse
                    inspect_warehouse(app)
                except Exception as exc:
                    log.warning(f"{const.APP_NAME}：跳过本次入仓识别，{exc}")
                current = getattr(getattr(app, "_stats", None), "current", None)
                if getattr(current, "_brn_blocked", False):
                    return OperationResult(False, "读名后未确认详情已关闭，已暂停入仓，请检查仓库页面")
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
                if (not ready or app is None or operation.ctx is not app.ctx
                        or getattr(operation, "starting", False) is True):
                    return ready
                current = getattr(getattr(app, "_stats", None), "current", None)
                if getattr(current, "_brn_blocked", False):
                    # 弹窗后补读失败时，不能用被遮挡的截图继续。仅在新画面重新核验。
                    from .warehouse import _idle, _services
                    try:
                        if not _idle(app.ctx, _services(app._stats), operation.last_screenshot):
                            return False
                    except Exception:
                        return False
                    current._brn_blocked = False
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
            (app_cls, "_push_summary", push_summary),
            (app_cls, "_finish_stats", finish_stats),
            (app_cls, "_settle_warehouse", settle_warehouse),
            (settle_cls, "_warehouse_ready", retry_after_notice(settle_cls._warehouse_ready)),
            (deposit_cls, "_warehouse_ready", retry_after_notice(deposit_cls._warehouse_ready)),
        ):
            self._changes.append((target, name, wrapper.__wrapped__, wrapper))
            setattr(target, name, wrapper)
