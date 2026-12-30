from one_dragon_qt.services.app_setting.app_setting_provider import AppSettingProvider, SettingType

from .const import APP_ID


class WatchSettingProvider(AppSettingProvider):
    app_id = APP_ID
    setting_type = SettingType.INTERFACE

    @staticmethod
    def get_setting_cls():
        from .setting_interface import WatchSettingInterface

        return WatchSettingInterface
