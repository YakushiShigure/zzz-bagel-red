"""用一条龙自己的导入器将安装包解到临时目录，验证独立加载和设置页发现。"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import Mock

OD = Path(os.environ.get("ZZZOD_ROOT", Path(sys.prefix).parent)).resolve()
sys.path.insert(0, str(OD / "src"))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from one_dragon.utils import os_utils


def check(folder, archive):
    os_utils.set_work_dir(str(folder))
    from one_dragon.base.operation.application.plugin_import_service import PluginImportService
    from one_dragon.base.operation.application.application_factory_manager import ApplicationFactoryManager
    from one_dragon.base.operation.application.plugin_info import PluginSource
    from one_dragon_qt.services.app_setting.app_setting_manager import AppSettingManager
    from PySide6.QtWidgets import QApplication

    class SandboxImporter(PluginImportService):
        @property
        def plugins_dir(self):
            return folder / "plugins"

    qt = QApplication.instance() or QApplication([])
    ctx = NS(current_instance_idx=1, listen_event=Mock(), unlisten_event=Mock(),
             run_context=NS(is_app_registered=lambda _: True))
    svc = SandboxImporter(ctx)
    svc.plugins_dir.mkdir()
    sys.path.insert(0, str(svc.plugins_dir))
    key = "bagel_red_names"
    info = svc.preview_plugins_from_zip(archive)
    print("preview", info)
    assert len(info) == 1 and info[0].version == "2.0.0"
    result = svc.import_plugin(archive)
    assert result.success, result.message
    assert result.plugin_dir.resolve() == (folder / "plugins" / key).resolve()
    fm = ApplicationFactoryManager(ctx, [(svc.plugins_dir, PluginSource.THIRD_PARTY)])
    ctx.factory_manager = fm
    factories = fm.discover_factories()
    assert len(factories) == 1, fm.scan_failures
    factory = factories[0]
    assert fm.get_plugin_info(key).version == "2.0.0"
    assert folder in Path(sys.modules[type(factory).__module__].__file__).resolve().parents
    assert factory.create_application(1, "default").app_id == key
    assert factory.create_config(1, "default") is not None
    assert factory.integration.status.startswith("独立运行")
    settings = AppSettingManager(ctx)
    assert set(settings._discover_providers()) == {key}
    from importlib import import_module
    provider = import_module(type(factory).__module__.rsplit(".", 1)[0] + ".app_setting")
    page = provider.WatchSettingProvider.get_setting_cls()(ctx)
    page.resize(800, 560)
    page.show()
    page.on_interface_shown()
    qt.processEvents()
    assert len(page.boxes) == 86
    assert page.store.path.is_relative_to(folder)
    page.close()
    assert "bagel" not in sys.modules
    factory.integration.close()
    print("PASS | ZIP 导入、工厂、独立应用、设置页、86 个复选框、卸载清理")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        try:
            check(Path(tmp).resolve(), Path(sys.argv[1]).resolve(strict=True))
        finally:
            logging.shutdown()
