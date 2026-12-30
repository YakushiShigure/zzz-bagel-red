"""与一条龙的亮色、暗色主题同步。搜索只影响可见行，不改变选择。"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QSignalBlocker
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget, QSizePolicy
from qfluentwidgets import (
    BodyLabel, CaptionLabel, CheckBox, InfoBarIcon, LineEdit,
    PrimaryPushButton, PushButton, ScrollArea, SimpleCardWidget, SubtitleLabel,
)
from one_dragon_qt.services.app_setting.app_setting_provider import GroupIdMixin
from one_dragon_qt.widgets.base_interface import BaseInterface

from .const import APP_NAME
from .names import NAMES, search_names
from .watchlist import WatchList


class WatchSettingInterface(BaseInterface, GroupIdMixin):
    def __init__(self, ctx, parent=None):
        super().__init__("bagel_red_names_settings", APP_NAME, "", parent=parent)
        self.ctx = ctx
        self.store = None
        self.chosen = frozenset()
        self.matches = NAMES
        self._cols = 0
        self._rendered = ()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 14, 22, 16)
        layout.setSpacing(14)

        title = QHBoxLayout()
        title.addWidget(SubtitleLabel("Z 级贵重物品", self))
        title.addStretch(1)
        self.count = BodyLabel(self)
        title.addWidget(self.count)
        layout.addLayout(title)

        tools = QHBoxLayout()
        tools.setSpacing(10)
        self.search = LineEdit(self)
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索物品名称")
        self.search.setAccessibleName("搜索物品名称")
        self.search.setMinimumWidth(108)
        self.all_btn = PrimaryPushButton("全选", self)
        self.none_btn = PushButton("全不选", self)
        for button in (self.all_btn, self.none_btn):
            button.setMinimumWidth(82)
        self.all_btn.setToolTip("选中全部 86 件，包括搜索隐藏的物品")
        self.none_btn.setToolTip("取消全部 86 件的关注，包括搜索隐藏的物品")
        tools.addWidget(self.search, 1)
        tools.addWidget(self.all_btn)
        tools.addWidget(self.none_btn)
        layout.addLayout(tools)

        card = SimpleCardWidget(self)
        content = QVBoxLayout(card)
        content.setContentsMargins(3, 4, 3, 4)
        self.scroll = ScrollArea(card)
        self.scroll.setFrameShape(ScrollArea.Shape.NoFrame)
        self.scroll.setStyleSheet("QScrollArea {background:transparent; border:none;}")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.scroll.setWidget(self.body)
        self.body.setAutoFillBackground(False)
        self.grid = QGridLayout(self.body)
        self.grid.setContentsMargins(16, 12, 18, 12)
        self.grid.setHorizontalSpacing(16)
        self.grid.setVerticalSpacing(6)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.boxes = {}
        for name in NAMES:
            box = CheckBox(name, self.body)
            box.setAccessibleName(name)
            box.setMinimumHeight(34)
            box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            box.toggled.connect(lambda state, n=name: self._single(n, state))
            box.hide()
            self.boxes[name] = box
        self._cell = max(222, max(b.sizeHint().width() for b in self.boxes.values()) + 24)
        self.empty = CaptionLabel("没有匹配的物品，换个关键词试试", self.body)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(90)
        self.empty.hide()
        content.addWidget(self.scroll)
        layout.addWidget(card, 1)
        self.scroll.viewport().installEventFilter(self)

        self.all_btn.clicked.connect(lambda: self._save(frozenset(NAMES)))
        self.none_btn.clicked.connect(lambda: self._save(frozenset()))
        self.search.textChanged.connect(self._filter)
        self._draw()
        self._sync()

    def on_interface_shown(self):
        self.search.clear()
        self._load()

    def _load(self):
        try:
            self.store = WatchList(self.ctx)
            self.chosen = self.store.read()
        except (OSError, ValueError, TypeError) as exc:
            self.store = None
            self.chosen = frozenset()
            self.show_info_bar("无法打开关注名单", str(exc), InfoBarIcon.ERROR, duration=6000)
        self.body.setEnabled(self.store is not None)
        self._sync()
        self.scroll.verticalScrollBar().setValue(0)

    def _single(self, name, state):
        self._save(self.chosen | {name} if state else self.chosen - {name})

    def _save(self, new):
        if self.store is None or self.store.instance_idx != self.ctx.current_instance_idx:
            self._load()
            return
        if new != self.chosen:
            try:
                self.store.save(new)
                self.chosen = new
            except (OSError, ValueError) as exc:
                self.show_info_bar("保存失败，已恢复上次选择", str(exc),
                                   InfoBarIcon.ERROR, duration=5500)
        self._sync()

    def _sync(self):
        for name, box in self.boxes.items():
            if box.isChecked() != (name in self.chosen):
                with QSignalBlocker(box):
                    box.setChecked(name in self.chosen)
        self.all_btn.setEnabled(self.store is not None and len(self.chosen) < len(NAMES))
        self.none_btn.setEnabled(self.store is not None and bool(self.chosen))
        self._count()

    def _count(self):
        prefix = f"匹配 {len(self.matches)} 件　" if self.search.text().strip() else ""
        self.count.setText(prefix + f"已关注 {len(self.chosen)} / {len(NAMES)}")

    def _filter(self, query):
        self.matches = search_names(query)
        self._draw()
        self.scroll.verticalScrollBar().setValue(0)
        self._count()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize and obj is self.scroll.viewport():
            self._draw()
        return super().eventFilter(obj, event)

    def _draw(self):
        cols = min(5, max(1, (self.scroll.viewport().width() - 34) // self._cell))
        if self._cols == cols and self._rendered == self.matches:
            return
        previous = self._cols
        self._cols, self._rendered = cols, self.matches
        while self.grid.count():
            self.grid.takeAt(0).widget().hide()
        for col in range(max(cols, previous)):
            self.grid.setColumnStretch(col, int(col < cols))
        if not self.matches:
            self.grid.addWidget(self.empty, 0, 0, 1, cols)
            self.empty.show()
        for index, name in enumerate(self.matches):
            box = self.boxes[name]
            self.grid.addWidget(box, index // cols, index % cols)
            box.show()
        self.grid.invalidate()
