"""Channel table: choose which channels to record and give them your own names."""

from __future__ import annotations

import json
import re

from PySide6 import QtCore, QtWidgets

from .backend import ANALOG, EMG, KIND_LABELS, ChannelInfo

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


def _suffix(ch: ChannelInfo, emg: ChannelInfo) -> str:
    """'accel x' for 'line.noraxon_g3_240ec.accel.x' given the EMG 'line.noraxon_g3_240ec'."""
    rest = ch.name[len(emg.name):] if ch.name.startswith(emg.name) else ch.name.rsplit("_", 1)[-1]
    return " ".join(p for p in re.split(r"[._\-\s]+", rest) if p)


class ChannelTable(QtWidgets.QTableWidget):
    """One row per channel. Ticks and names are remembered between sessions."""

    selection_changed = QtCore.Signal()

    def __init__(self, settings: QtCore.QSettings, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(0, 5, parent)
        self.settings = settings
        self.channels: list[ChannelInfo] = []
        self._updating = False
        self.setHorizontalHeaderLabels(["Record", "Name (body part)", "Type", "Sensor", "SDK channel"])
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
            prefs[ch.name] = {"checked": self._checked(row), "label": self._label(row)}
        self.settings.setValue(PREFS_KEY, json.dumps(prefs))

    # -- building ---------------------------------------------------------------
    def set_channels(self, channels: list[ChannelInfo]) -> None:
        # Group rows by sensor: each sensor's EMG first, then its other channels.
        order = {EMG: 0, ANALOG: 1}
        self.channels = sorted(channels, key=lambda c: (sensor_serial(c) == "", sensor_serial(c),
                                                        order.get(c.kind, 2)))
        prefs = self._prefs()
        self._updating = True
        self.setRowCount(len(self.channels))
        for row, ch in enumerate(self.channels):
            pref = prefs.get(ch.name, {})
            checked = pref.get("checked", ch.kind != ANALOG)  # extra analog lines off by default
            rec = QtWidgets.QTableWidgetItem()
            rec.setFlags(QtCore.Qt.ItemFlag.ItemIsUserCheckable | QtCore.Qt.ItemFlag.ItemIsEnabled)
            rec.setCheckState(QtCore.Qt.CheckState.Checked if checked else QtCore.Qt.CheckState.Unchecked)
            self.setItem(row, COL_RECORD, rec)
            name = QtWidgets.QTableWidgetItem(pref.get("label", ""))
            name.setToolTip("Double-click to type the muscle or body part, e.g. 'Biceps LT'")
            self.setItem(row, COL_NAME, name)
            for col, text, tip in ((COL_TYPE, KIND_LABELS.get(ch.kind, ch.kind), ch.units),
                                   (COL_SENSOR, sensor_serial(ch) or "—", ch.device),
                                   (COL_ID, ch.name, ch.source_id)):
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(QtCore.Qt.ItemFlag.ItemIsEnabled | QtCore.Qt.ItemFlag.ItemIsSelectable)
                item.setToolTip(tip or text)
                self.setItem(row, col, item)
        self._updating = False
        self.selection_changed.emit()

    # -- access -----------------------------------------------------------------
    def _checked(self, row: int) -> bool:
        return self.item(row, COL_RECORD).checkState() == QtCore.Qt.CheckState.Checked

    def _label(self, row: int) -> str:
        return self.item(row, COL_NAME).text().strip()

    def _row(self, name: str) -> int:
        return next(i for i, c in enumerate(self.channels) if c.name == name)

    def selected(self) -> list[str]:
        return [c.name for row, c in enumerate(self.channels) if self._checked(row)]

    def labels(self) -> dict[str, str]:
        return {c.name: self._label(row) for row, c in enumerate(self.channels)}

    def set_checked(self, names: set[str] | None, on: bool) -> None:
        """Tick or untick the named channels (all channels if ``names`` is None)."""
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
        """Tick only the channels that belong to an EMG sensor with a serial number."""
        serials = self.my_sensor_serials()
        keep = {c.name for c in self.channels if sensor_serial(c) in serials and c.kind == EMG}
        self.set_checked(None, False)
        self.set_checked(keep, True)
        return len(keep)

    # -- editing ----------------------------------------------------------------
    def _item_changed(self, item: QtWidgets.QTableWidgetItem) -> None:
        if self._updating:
            return
        row = item.row()
        ch = self.channels[row]
        if item.column() == COL_NAME and ch.kind == EMG and sensor_serial(ch):
            # Naming a sensor's EMG names its other channels (e.g. IMU) too.
            label = self._label(row)
            self._updating = True
            for r, other in enumerate(self.channels):
                if r != row and other.kind != EMG and sensor_serial(other) == sensor_serial(ch):
                    self.item(r, COL_NAME).setText(f"{label} {_suffix(other, ch)}" if label else "")
            self._updating = False
        self._save_prefs()
        if item.column() == COL_RECORD:
            self.selection_changed.emit()
