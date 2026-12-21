"""Channel table: choose which channels to record and give them your own names."""

from __future__ import annotations

import json
import re

from PySide6 import QtCore, QtWidgets

from .backend import ANALOG, EMG, ChannelInfo, imu_parts

_SERIAL_PATTERNS = [re.compile(r"g3_([0-9a-z]{4,})", re.I), re.compile(r"serial[_.]([0-9a-z]+)", re.I)]
COL_RECORD, COL_NAME, COL_TYPE, COL_SENSOR, COL_ID = range(5)
PREFS_KEY = "channel_prefs"


def sensor_serial(ch: ChannelInfo) -> str:
    """Serial number of the physical sensor a channel belongs to, if it can be told."""
    for text in (ch.name, ch.source_id):
        for pat in _SERIAL_PATTERNS:
            m = pat.search(text or "")
            if m:
                return m.group(1).lower()
    return ""


class ChannelTable(QtWidgets.QTableWidget):
    """One row per channel. Ticks and names you type are remembered between sessions.

    Names default to the labels from Noraxon's hardware setup, so renaming a
    sensor there shows up here on the next Connect. IMU lines are named after
    their sensor, e.g. "Biceps Acc X".
    """

    selection_changed = QtCore.Signal()

    def __init__(self, settings: QtCore.QSettings, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(0, 5, parent)
        self.settings = settings
        self.channels: list[ChannelInfo] = []
        self.all_channels: list[ChannelInfo] = []
        self.show_unassigned = False
        self._custom: dict[str, str] = {}  # names typed in the app, by channel
        self._updating = False
        self.setHorizontalHeaderLabels(["Record", "Name", "Type", "Sensor", "SDK channel"])
        self.verticalHeader().setVisible(False)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.DoubleClicked
                             | QtWidgets.QAbstractItemView.EditTrigger.SelectedClicked
                             | QtWidgets.QAbstractItemView.EditTrigger.EditKeyPressed)
        header = self.horizontalHeader()
        header.setSectionResizeMode(COL_RECORD, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_NAME, QtWidgets.QHeaderView.ResizeMode.Stretch)
        for col in (COL_TYPE, COL_SENSOR, COL_ID):
            header.setSectionResizeMode(col, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.itemChanged.connect(self._item_changed)

    # -- persistence ------------------------------------------------------------
    def _prefs(self) -> dict:
        raw = self.settings.value(PREFS_KEY, "")
        try:
            return json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            return {}

    def _save_prefs(self) -> None:
        prefs = self._prefs()
        for row, ch in enumerate(self.channels):
            prefs[ch.name] = {"checked": self._checked(row), "label": self._custom.get(ch.name, "")}
        self.settings.setValue(PREFS_KEY, json.dumps(prefs))

    # -- naming -----------------------------------------------------------------
    def _sensor_name(self, serial: str) -> str:
        """Name of a sensor: what you typed for its EMG, else the hardware-setup label."""
        for ch in self.channels:
            if ch.kind == EMG and sensor_serial(ch) == serial:
                return self._custom.get(ch.name) or ch.default_label or serial
        return serial

    def _auto_label(self, ch: ChannelInfo) -> str:
        """Name shown when you haven't typed one."""
        parts = imu_parts(ch.name, ch.units) if ch.kind == ANALOG else None
        serial = sensor_serial(ch)
        if parts and serial:
            return " ".join(p for p in (self._sensor_name(serial), *parts) if p)
        return ch.default_label

    def _refresh_names(self) -> None:
        self._updating = True
        for row, ch in enumerate(self.channels):
            self.item(row, COL_NAME).setText(self._custom.get(ch.name) or self._auto_label(ch))
        self._updating = False

    # -- building ---------------------------------------------------------------
    def set_channels(self, channels: list[ChannelInfo]) -> None:
        self.all_channels = list(channels)
        # Channels not tied to a physical sensor are hidden, unless that would hide everything.
        with_sensor = [c for c in channels if sensor_serial(c)]
        shown = channels if (self.show_unassigned or not with_sensor) else with_sensor
        # Group rows by sensor: each sensor's EMG first, then its IMU lines.
        order = {EMG: 0, ANALOG: 1}
        self.channels = sorted(shown, key=lambda c: (sensor_serial(c) == "", sensor_serial(c),
                                                     order.get(c.kind, 2), c.name))
        prefs = self._prefs()
        self._custom = {c.name: prefs[c.name]["label"] for c in self.channels
                        if prefs.get(c.name, {}).get("label")}
        self._updating = True
        self.setRowCount(len(self.channels))
        for row, ch in enumerate(self.channels):
            pref = prefs.get(ch.name, {})
            checked = pref.get("checked", ch.kind != ANALOG)  # IMU lines off by default
            rec = QtWidgets.QTableWidgetItem()
            rec.setFlags(QtCore.Qt.ItemFlag.ItemIsUserCheckable | QtCore.Qt.ItemFlag.ItemIsEnabled)
            rec.setCheckState(QtCore.Qt.CheckState.Checked if checked else QtCore.Qt.CheckState.Unchecked)
            self.setItem(row, COL_RECORD, rec)
            name = QtWidgets.QTableWidgetItem()
            name.setToolTip("Double-click to type your own name. Clear it to go back to the "
                            "name from the Noraxon hardware setup.")
            self.setItem(row, COL_NAME, name)
            for col, text, tip in ((COL_TYPE, ch.type_label, ch.units),
                                   (COL_SENSOR, sensor_serial(ch) or "—", ch.device),
                                   (COL_ID, ch.name, ch.source_id)):
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(QtCore.Qt.ItemFlag.ItemIsEnabled | QtCore.Qt.ItemFlag.ItemIsSelectable)
                item.setToolTip(tip or text)
                self.setItem(row, col, item)
        self._updating = False
        self._refresh_names()
        self.selection_changed.emit()

    def set_show_unassigned(self, on: bool) -> None:
        self.show_unassigned = on
        self.set_channels(self.all_channels)

    # -- access -----------------------------------------------------------------
    def _checked(self, row: int) -> bool:
        return self.item(row, COL_RECORD).checkState() == QtCore.Qt.CheckState.Checked

    def _row(self, name: str) -> int:
        return next(i for i, c in enumerate(self.channels) if c.name == name)

    def selected(self) -> list[str]:
        """Ticked channels among those shown (hidden channels are never recorded)."""
        return [c.name for row, c in enumerate(self.channels) if self._checked(row)]

    def labels(self) -> dict[str, str]:
        """The name shown for each channel ('' means: use the SDK name)."""
        return {c.name: self.item(row, COL_NAME).text().strip() for row, c in enumerate(self.channels)}

    def set_checked(self, names: set[str] | None, on: bool) -> None:
        """Tick or untick the named channels (all shown channels if ``names`` is None)."""
        state = QtCore.Qt.CheckState.Checked if on else QtCore.Qt.CheckState.Unchecked
        self._updating = True
        for row, ch in enumerate(self.channels):
            if names is None or ch.name in names:
                self.item(row, COL_RECORD).setCheckState(state)
        self._updating = False
        self._save_prefs()
        self.selection_changed.emit()

    def set_label(self, name: str, label: str) -> None:
        self.item(self._row(name), COL_NAME).setText(label)

    def my_sensor_serials(self) -> set[str]:
        """Serials of the EMG sensors in the profile."""
        return {s for c in self.channels if c.kind == EMG and (s := sensor_serial(c))}

    def select_my_sensors(self) -> int:
        """Tick only the EMG channels of sensors with a serial number."""
        serials = self.my_sensor_serials()
        keep = {c.name for c in self.channels if sensor_serial(c) in serials and c.kind == EMG}
        self.set_checked(None, False)
        self.set_checked(keep, True)
        return len(keep)

    # -- editing ----------------------------------------------------------------
    def _item_changed(self, item: QtWidgets.QTableWidgetItem) -> None:
        if self._updating:
            return
        ch = self.channels[item.row()]
        if item.column() == COL_NAME:
            text = item.text().strip()
            if text and text != self._auto_label(ch):
                self._custom[ch.name] = text
            else:
                self._custom.pop(ch.name, None)
            # Naming a sensor's EMG renames its IMU lines too.
            self._refresh_names()
        self._save_prefs()
        if item.column() == COL_RECORD:
            self.selection_changed.emit()
