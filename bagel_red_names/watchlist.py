"""每个一条龙实例一份名单。同一账号在独立运行与联动时使用同一份文件。"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import tempfile
from threading import RLock

from one_dragon.utils import os_utils

from .const import APP_ID
from .names import NAMES, name_key

_LOCK = RLock()
_ALL = frozenset(NAMES)
_LOOKUP = {name_key(n): n for n in NAMES}


def _legacy(path: Path) -> frozenset[str]:
    # 旧提醒文件属于本机 01。只接收明确标成 watch 的白名单，不把 known 当作待关注。
    if not path.is_file():
        return frozenset()
    with path.open("r", encoding="utf-8-sig", newline="") as source:
        rows = [r for r in csv.reader(source) if r and not r[0].strip().startswith("#")]
    if not any(len(r) >= 2 and r[0].strip() == "mode" and r[1].strip() == "watch"
               for r in rows):
        return frozenset()
    return frozenset(_LOOKUP[k] for r in rows if (k := name_key(r[0])) in _LOOKUP)


class WatchList:
    def __init__(self, ctx, instance_idx=None):
        idx = int(ctx.current_instance_idx if instance_idx is None else instance_idx)
        self.instance_idx = idx
        root = Path(os_utils.get_work_dir())
        getter = getattr(ctx, "get_plugin_data_dir", None)
        folder = Path(getter(APP_ID)) if callable(getter) else root / "plugin_data" / APP_ID
        self.path = folder / f"watch_{idx:02d}.json"
        self._csv = root / "config" / "bagel_red_item_alert.csv"

    def read(self) -> frozenset[str]:
        with _LOCK:
            if not self.path.exists():
                initial = _legacy(self._csv) if self.instance_idx == 1 else frozenset()
                if initial:
                    self.save(initial)
                return initial
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or data.get("schema") != 1:
                raise ValueError("关注名单格式不兼容")
            items = data.get("names")
            if not isinstance(items, list) or not all(isinstance(v, str) for v in items):
                raise ValueError("关注名单格式错误")
            return _ALL.intersection(items)

    def save(self, chosen) -> None:
        watch = frozenset(chosen)
        if not watch <= _ALL:
            raise ValueError("名单含有不支持的物品")
        data = {"schema": 1, "names": [n for n in NAMES if n in watch]}
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent,
                    prefix=self.path.name + ".", suffix=".tmp", delete=False,
                ) as target:
                    tmp = Path(target.name)
                    json.dump(data, target, ensure_ascii=False, indent=2)
                    target.write("\n")
                os.replace(tmp, self.path)
            finally:
                if tmp is not None:
                    tmp.unlink(missing_ok=True)
