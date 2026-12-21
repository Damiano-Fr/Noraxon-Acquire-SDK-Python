"""Desktop recorder: connect to Noraxon sensors, watch signals live, save CSVs."""

from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from .backend import ANALOG, EMG, KIND_LABELS, MOTION, AcquisitionBackend, ChannelInfo
from .channels_panel import ChannelTable
from .recording import Recording, quaternion_w

POLL_MS = 40
MAX_DISPLAY_POINTS = 2500
QUAT_COLORS = {"X": "#e45756", "Y": "#54a24b", "Z": "#4c78a8", "W": "#b0b0b0"}


DEFAULT_Y_RANGE = {EMG: 500.0, ANALOG: 2000.0, MOTION: 1.0}
MARKER_PEN = pg.mkPen("#d62728", width=1.5, style=QtCore.Qt.PenStyle.DashLine)


class LivePlots(QtWidgets.QWidget):
    """Stacked scrolling plots, one per channel, sharing the time axis.

    The bar on top switches between dynamic (auto-scaled) and a fixed ±range
    applied to every plot in the tab. The choice is remembered per tab.
    """

    def __init__(self, kind: str, settings: QtCore.QSettings | None = None,
                 parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.kind = kind
        self.settings = settings
        self.layout_widget = pg.GraphicsLayoutWidget()
        self.layout_widget.setBackground("w")

        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(6, 4, 6, 0)
        self.chk_auto = QtWidgets.QCheckBox("Dynamic Y axis")
        self.chk_auto.setToolTip("Rescale each plot to its own signal as it changes")
        self.spin_range = QtWidgets.QDoubleSpinBox()
        self.spin_range.setRange(0.001, 1e7)
        self.spin_range.setDecimals(3 if kind == MOTION else 1)
        self.spin_range.setSingleStep(0.1 if kind == MOTION else 50)
        self.spin_range.setPrefix("± ")
        self.spin_range.setToolTip("Same fixed Y range for every plot in this tab")
        self.lbl_units = QtWidgets.QLabel("")
        auto, rng = self._load_scale()
        self.chk_auto.setChecked(auto)
        self.spin_range.setValue(rng)
        bar.addWidget(self.chk_auto)
        bar.addSpacing(12)
        bar.addWidget(QtWidgets.QLabel("Fixed range for all plots:"))
        bar.addWidget(self.spin_range)
        bar.addWidget(self.lbl_units)
        bar.addStretch(1)
        self.chk_auto.toggled.connect(self._scale_changed)
        self.spin_range.valueChanged.connect(self._scale_changed)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(bar)
        lay.addWidget(self.layout_widget)
        self.curves: dict[str, dict[str, pg.PlotDataItem]] = {}
        self.plots: list[pg.PlotItem] = []
        self.marker_lines: list[pg.InfiniteLine] = []
        self.channels: list[ChannelInfo] = []
        self._apply_scale()

    # -- y scale --------------------------------------------------------------
    def _load_scale(self) -> tuple[bool, float]:
        default = (self.kind != MOTION, DEFAULT_Y_RANGE[self.kind])
        if self.settings is None:
            return default
        auto = self.settings.value(f"yscale/{self.kind}/auto", default[0])
        rng = self.settings.value(f"yscale/{self.kind}/range", default[1])
        return str(auto).lower() in ("true", "1"), float(rng)

    def _scale_changed(self, *_args) -> None:
        if self.settings is not None:
            self.settings.setValue(f"yscale/{self.kind}/auto", self.chk_auto.isChecked())
            self.settings.setValue(f"yscale/{self.kind}/range", self.spin_range.value())
        self._apply_scale()

    def set_dynamic(self, on: bool) -> None:
        self.chk_auto.setChecked(on)

    def set_fixed_range(self, value: float) -> None:
        self.chk_auto.setChecked(False)
        self.spin_range.setValue(value)

    def _apply_scale(self) -> None:
        auto = self.chk_auto.isChecked()
        self.spin_range.setEnabled(not auto)
        r = self.spin_range.value()
        for plot in self.plots:
            if auto:
                plot.enableAutoRange(axis="y")
            else:
                plot.disableAutoRange(axis="y")
                plot.setYRange(-r, r, padding=0)

    # -- markers ----------------------------------------------------------------
    def add_marker(self, t: float, text: str) -> None:
        for i, plot in enumerate(self.plots):
            line = pg.InfiniteLine(pos=t, angle=90, movable=False, pen=MARKER_PEN,
                                   label=text if i == 0 and text else None,
                                   labelOpts={"position": 0.9, "color": "#d62728",
                                              "fill": (255, 255, 255, 200)})
            plot.addItem(line, ignoreBounds=True)
            self.marker_lines.append(line)

    # -- channels ---------------------------------------------------------------
    def set_channels(self, channels: list[ChannelInfo]) -> None:
        self.layout_widget.clear()
        self.curves.clear()
        self.plots = []
        self.marker_lines = []
        self.channels = [c for c in channels if c.kind == self.kind]
        units = sorted({c.units for c in self.channels if c.units})
        self.lbl_units.setText(", ".join(units))
        first = None
        for row, ch in enumerate(self.channels):
            plot = self.layout_widget.addPlot(row=row, col=0)
            self.plots.append(plot)
            plot.showGrid(x=True, y=True, alpha=0.2)
            plot.setLabel("left", ch.display, units=None)
            plot.setMenuEnabled(False)
            plot.setMouseEnabled(x=False, y=True)
            if self.kind != MOTION:
                plot.setLabel("left", f"{ch.display} ({ch.units})" if ch.units else ch.display)
                self.curves[ch.name] = {"": plot.plot(pen=pg.mkPen("#4c78a8", width=1))}
            else:
                if row == 0:
                    legend = plot.addLegend(offset=(5, 5), colCount=4, brush=(255, 255, 255, 200))
                    legend.setLabelTextColor("#333")
                self.curves[ch.name] = {
                    a: plot.plot(pen=pg.mkPen(QUAT_COLORS[a], width=1.5), name=a) for a in "XYZW"
                }
            if first is None:
                first = plot
            else:
                plot.setXLink(first)
            if row == len(self.channels) - 1:
                plot.setLabel("bottom", "Time", units="s")
        self._apply_scale()

    def update_from(self, rec: Recording, window_s: float) -> None:
        for ch in self.channels:
            buf = rec.data[ch.name]
            n_total = len(buf)
            if n_total == 0:
                continue
            n = int(window_s * ch.sampling_freq)
            y = buf.tail(n)
            step = max(1, len(y) // MAX_DISPLAY_POINTS)
            y = y[::step]
            t = (n_total - len(buf.tail(n)) + np.arange(len(y)) * step) / ch.sampling_freq
            curves = self.curves[ch.name]
            if self.kind != MOTION:
                curves[""].setData(t, y, connect="finite")
            else:
                w = quaternion_w(y)
                for j, axis in enumerate("XYZ"):
                    curves[axis].setData(t, y[:, j], connect="finite")
                curves["W"].setData(t, w, connect="finite")


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, backend_factory: Callable[[int], AcquisitionBackend], mode_label: str,
                 output_dir: Path, settings: QtCore.QSettings | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"Noraxon Recorder ({mode_label})")
        self.resize(1200, 800)
        self._factory = backend_factory
        self.backend: AcquisitionBackend | None = None
        self.channels: list[ChannelInfo] = []
        self.recording: Recording | None = None
        self.output_dir = output_dir

        self.settings = settings or QtCore.QSettings("NoraxonRecorder", "NoraxonRecorder")
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self._tick)

        self._build_ui(mode_label)
        self._set_state("disconnected")

    # -- UI ----------------------------------------------------------------
    def _build_ui(self, mode_label: str) -> None:
        side = QtWidgets.QWidget()
        side.setFixedWidth(300)
        form = QtWidgets.QVBoxLayout(side)

        src = QtWidgets.QGroupBox("Sensors")
        src_l = QtWidgets.QVBoxLayout(src)
        src_l.addWidget(QtWidgets.QLabel(f"Source: <b>{mode_label}</b>"))
        self.chk_emg = QtWidgets.QCheckBox("EMG (and sensor IMU)")
        self.chk_motion = QtWidgets.QCheckBox("Motion (MyoMotion)")
        self.chk_emg.setChecked(True)
        self.chk_motion.setChecked(True)
        src_l.addWidget(self.chk_emg)
        src_l.addWidget(self.chk_motion)
        self.btn_connect = QtWidgets.QPushButton("Connect…")
        self.btn_connect.clicked.connect(self.connect_device)
        src_l.addWidget(self.btn_connect)
        self.lbl_channels = QtWidgets.QLabel("Not connected")
        self.lbl_channels.setWordWrap(True)
        src_l.addWidget(self.lbl_channels)
        sel_row = QtWidgets.QHBoxLayout()
        self.btn_mine = QtWidgets.QPushButton("My sensors only")
        self.btn_mine.setToolTip("Tick only the EMG sensors that have a serial number in the profile")
        self.btn_all = QtWidgets.QPushButton("All")
        self.btn_none = QtWidgets.QPushButton("None")
        self.btn_mine.clicked.connect(self._select_my_sensors)
        self.btn_all.clicked.connect(lambda: self.table.set_checked(None, True))
        self.btn_none.clicked.connect(lambda: self.table.set_checked(None, False))
        src_l.addWidget(self.btn_mine)
        sel_row.addWidget(self.btn_all, 1)
        sel_row.addWidget(self.btn_none, 1)
        src_l.addLayout(sel_row)
        self.chk_unassigned = QtWidgets.QCheckBox("Show channels without a sensor")
        self.chk_unassigned.setToolTip("Generic lines such as 'line.1' that no sensor serial number "
                                       "belongs to. Hidden channels are never recorded.")
        self.chk_unassigned.toggled.connect(lambda on: self.table.set_show_unassigned(on))
        src_l.addWidget(self.chk_unassigned)
        form.addWidget(src)

        rec = QtWidgets.QGroupBox("Recording")
        rec_l = QtWidgets.QFormLayout(rec)
        self.txt_name = QtWidgets.QLineEdit()
        self.txt_name.setPlaceholderText("auto (date and time)")
        rec_l.addRow("Name", self.txt_name)
        folder_row = QtWidgets.QHBoxLayout()
        self.lbl_folder = QtWidgets.QLineEdit(str(self.output_dir))
        self.lbl_folder.setReadOnly(True)
        btn_folder = QtWidgets.QPushButton("…")
        btn_folder.setFixedWidth(28)
        btn_folder.clicked.connect(self._choose_folder)
        folder_row.addWidget(self.lbl_folder)
        folder_row.addWidget(btn_folder)
        rec_l.addRow("Folder", folder_row)
        self.spin_window = QtWidgets.QDoubleSpinBox()
        self.spin_window.setRange(1, 60)
        self.spin_window.setValue(5)
        self.spin_window.setSuffix(" s")
        rec_l.addRow("Plot window", self.spin_window)
        self.btn_start = QtWidgets.QPushButton("● Start")
        self.btn_start.clicked.connect(self.start_recording)
        self.btn_stop = QtWidgets.QPushButton("■ Stop and save")
        self.btn_stop.clicked.connect(self.stop_recording)
        rec_l.addRow(self.btn_start)
        rec_l.addRow(self.btn_stop)
        self.txt_marker = QtWidgets.QLineEdit()
        self.txt_marker.setPlaceholderText("marker text (optional)")
        self.txt_marker.returnPressed.connect(self.add_marker)
        self.btn_marker = QtWidgets.QPushButton("⚑ Add marker  (Ctrl+M)")
        self.btn_marker.setToolTip("Mark this moment; the time and text are saved to <name>_markers.csv")
        self.btn_marker.clicked.connect(self.add_marker)
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+M"), self, activated=self.add_marker)
        rec_l.addRow(self.txt_marker)
        rec_l.addRow(self.btn_marker)
        self.lbl_markers = QtWidgets.QLabel("")
        rec_l.addRow(self.lbl_markers)
        self.lbl_time = QtWidgets.QLabel("00:00.0")
        f = self.lbl_time.font()
        f.setPointSize(f.pointSize() + 10)
        self.lbl_time.setFont(f)
        self.lbl_time.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        rec_l.addRow(self.lbl_time)
        form.addWidget(rec)

        self.lbl_loss = QtWidgets.QLabel("")
        self.lbl_loss.setWordWrap(True)
        self.lbl_loss.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        form.addWidget(self.lbl_loss)
        form.addStretch(1)

        self.tabs = QtWidgets.QTabWidget()
        self.table = ChannelTable(self.settings)
        self.table.selection_changed.connect(self._update_channel_label)
        channels_tab = QtWidgets.QWidget()
        ct = QtWidgets.QVBoxLayout(channels_tab)
        hint = QtWidgets.QLabel(
            "Tick the channels to record. Names come from the labels in Noraxon's hardware "
            "setup; double-click a name to type your own (clear it to go back). Naming a "
            "sensor's EMG also names its IMU lines. Ticks and names are remembered.")
        hint.setWordWrap(True)
        ct.addWidget(hint)
        ct.addWidget(self.table)
        self.emg_plots = LivePlots(EMG, self.settings)
        self.analog_plots = LivePlots(ANALOG, self.settings)
        self.motion_plots = LivePlots(MOTION, self.settings)
        self.tabs.addTab(channels_tab, "Channels")
        self.tabs.addTab(self.emg_plots, "EMG")
        self.tabs.addTab(self.analog_plots, "IMU")
        self.tabs.addTab(self.motion_plots, "Motion")
        self.channels_tab = channels_tab

        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)

        right = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        right.addWidget(self.tabs)
        right.addWidget(self.log)
        right.setSizes([650, 150])

        central = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(central)
        h.addWidget(side)
        h.addWidget(right, 1)
        self.setCentralWidget(central)

    def _set_state(self, state: str) -> None:
        self.state = state
        self.btn_connect.setEnabled(state in ("disconnected", "connected"))
        self.chk_emg.setEnabled(state == "disconnected")
        self.chk_motion.setEnabled(state == "disconnected")
        self.btn_start.setEnabled(state == "connected")
        for w in (self.table, self.btn_mine, self.btn_all, self.btn_none, self.chk_unassigned):
            w.setEnabled(state == "connected")
        self.btn_stop.setEnabled(state == "recording")
        self.btn_marker.setEnabled(state == "recording")
        self.txt_marker.setEnabled(state == "recording")
        self.btn_connect.setText("Reconnect…" if state == "connected" else "Connect…")

    def log_msg(self, text: str) -> None:
        stamp = QtCore.QTime.currentTime().toString("HH:mm:ss")
        self.log.appendPlainText(f"[{stamp}] {text}")

    def _error(self, title: str, exc: Exception) -> None:
        self.log_msg(f"{title}: {exc}")
        QtWidgets.QMessageBox.critical(self, title, str(exc))

    def _choose_folder(self) -> None:
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Save recordings to", str(self.output_dir))
        if d:
            self.output_dir = Path(d)
            self.lbl_folder.setText(d)

    # -- actions -----------------------------------------------------------
    def connect_device(self) -> None:
        if not (self.chk_emg.isChecked() or self.chk_motion.isChecked()):
            QtWidgets.QMessageBox.warning(self, "Nothing selected", "Select EMG, motion or both.")
            return
        self._release_backend()
        try:
            self.backend = self._factory(int(self.winId()))
            self.channels = self.backend.connect(self.chk_emg.isChecked(), self.chk_motion.isChecked(),
                                                 include_analog=self.chk_emg.isChecked())
        except Exception as exc:
            self._release_backend()
            self._set_state("disconnected")
            self.lbl_channels.setText("Not connected")
            self._error("Connection failed", exc)
            return
        devices = self.backend.device_summary()
        if devices:
            self.log_msg("Devices in the Noraxon profile: " + "; ".join(devices))
        for c in self.channels:
            where = f", device: {c.device}" if c.device else ""
            named = f", setup name: {c.default_label}" if c.default_label else ""
            self.log_msg(f"Channel {c.name} ({c.type_label}{named}{where}; id: {c.source_id})")
        self.table.set_channels(self.channels)
        self.tabs.setCurrentWidget(self.channels_tab)
        self._set_state("connected")
        self._update_channel_label()

    # -- channel selection ---------------------------------------------------
    def selected_channels(self) -> list[str]:
        return self.table.selected()

    def _select_my_sensors(self) -> None:
        serials = sorted(self.table.my_sensor_serials())
        if not serials:
            QtWidgets.QMessageBox.information(
                self, "No serial numbers", "No EMG channel names include a sensor serial number, "
                "so tick the channels by hand.")
            return
        n = self.table.select_my_sensors()
        self.log_msg(f"Ticked {n} channel(s) of sensors {', '.join(serials)}")

    def _uncheck(self, names: set[str]) -> None:
        self.table.set_checked(names, False)

    def _update_channel_label(self, active: list[ChannelInfo] | None = None) -> None:
        chosen = set(self.selected_channels())
        chans = [c for c in (active or self.channels) if c.name in chosen]
        counts = ", ".join(f"{sum(c.kind == k for c in chans)} {KIND_LABELS[k]}"
                           for k in (EMG, ANALOG, MOTION) if any(c.kind == k for c in self.table.channels))
        text = f"Selected: {counts or 'none'} (of {len(self.table.channels)} shown)"
        if active:
            rates = sorted({f"{c.sampling_freq:g} Hz" for c in active})
            text += f"\nRate: {', '.join(rates)}"
        self.lbl_channels.setText(text)

    def start_recording(self) -> None:
        assert self.backend is not None
        names = self.selected_channels()
        if not names:
            QtWidgets.QMessageBox.warning(self, "No channels", "Tick at least one channel to record.")
            return
        try:
            active = self.backend.select(names)
            self.backend.start()
        except Exception as exc:
            self._error("Could not start", exc)
            return
        labels = self.table.labels()
        active = [replace(c, label=labels.get(c.name, "")) for c in active]
        for plots in (self.emg_plots, self.analog_plots, self.motion_plots):
            plots.set_channels(active)
        first_kind = next(k for k in (EMG, ANALOG, MOTION) if any(c.kind == k for c in active))
        self.tabs.setCurrentWidget({EMG: self.emg_plots, ANALOG: self.analog_plots,
                                    MOTION: self.motion_plots}[first_kind])
        self._update_channel_label(active)
        for c in active:
            self.log_msg(f"Recording {c.display} [{c.name}] at {c.sampling_freq:g} Hz")
        self.recording = Recording(active)
        self._t_start = time.monotonic()
        self.lbl_markers.setText("")
        self.lbl_loss.setText("")
        self._set_state("recording")
        self.timer.start()
        self.log_msg("Recording started")

    def add_marker(self) -> None:
        if self.state != "recording" or self.recording is None:
            return
        t = time.monotonic() - self._t_start
        text = self.txt_marker.text().strip()
        marker = self.recording.add_marker(t, text)
        for plots in (self.emg_plots, self.analog_plots, self.motion_plots):
            plots.add_marker(marker.time_s, marker.text)
        self.txt_marker.clear()
        n = len(self.recording.markers)
        self.lbl_markers.setText(f"{n} marker{'s' if n != 1 else ''}")
        self.log_msg(f"Marker at {marker.time_s:.2f} s" + (f": {marker.text}" if marker.text else ""))

    def _tick(self) -> None:
        if self.recording is None or self.backend is None:
            return
        try:
            self.recording.add(self.backend.poll())
        except Exception as exc:
            self.timer.stop()
            self._error("Streaming error", exc)
            self.stop_recording()
            return
        self._refresh_plots()
        secs = self.recording.duration()
        self.lbl_time.setText(f"{int(secs // 60):02d}:{secs % 60:04.1f}")

    def _refresh_plots(self) -> None:
        window = self.spin_window.value()
        for plots in (self.emg_plots, self.analog_plots, self.motion_plots):
            plots.update_from(self.recording, window)

    def stop_recording(self) -> None:
        self.timer.stop()
        if self.backend is None or self.recording is None:
            return
        self._set_state("saving")
        try:
            self.recording.add(self.backend.poll())
        except Exception:
            pass
        try:
            self.backend.stop()
        except Exception as exc:
            self.log_msg(f"Stop reported an error: {exc}")
        self.recording.wall_seconds = time.monotonic() - self._t_start
        self.log_msg(f"Recording stopped after {self.recording.wall_seconds:.1f} s")
        self._recover()
        self._check_loops()
        self._check_rates()
        self._refresh_plots()
        self._save()
        self._set_state("connected")

    def _recover(self) -> None:
        rec = self.recording
        lossy = {n: rec.loss_percent(n) for n in rec.channels if rec.loss_percent(n) > 0}
        if not lossy:
            self.log_msg("No data loss")
            return
        for n, pct in lossy.items():
            self.log_msg(f"{pct:.3f}% data loss on {n}, recovering…")
        dlg = QtWidgets.QProgressDialog("Recovering lost samples…", None, 0, 100, self)
        dlg.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(300)

        def progress(name: str, done: int, total: int) -> None:
            dlg.setLabelText(f"Recovering {name} ({done}/{total})")
            dlg.setValue(int(100 * done / max(total, 1)))
            QtWidgets.QApplication.processEvents()

        try:
            rec.recover(self.backend, progress)
        except Exception as exc:
            self._error("Recovery incomplete", exc)
        finally:
            dlg.close()
        lines = [f"{n}: {rec.loss_before_recovery.get(n, 0):.3f}% → {rec.loss_percent(n):.3f}%"
                 for n in lossy]
        self.lbl_loss.setText("<b>Data loss</b> (before → after recovery)<br>" + "<br>".join(lines))
        for line in lines:
            self.log_msg(line)

    def _check_rates(self) -> None:
        bad = self.recording.rate_mismatches()
        for name, eff in bad.items():
            ch = self.recording.channels[name]
            self.log_msg(
                f"WARNING: {name} reports {ch.sampling_freq:g} Hz but delivered about {eff:.0f} "
                f"samples per second, so its time axis is wrong. Set the sample rate the device "
                f"really uses in the Noraxon hardware setup (e.g. the Ultium limits EMG to "
                f"2000 Hz while the EMG IMU is on).")
        if bad:
            self.lbl_loss.setText(self.lbl_loss.text() + ("<br>" if self.lbl_loss.text() else "")
                                  + "<b>Sampling rate mismatch</b> on " + ", ".join(bad)
                                  + ". See the log.")

    def _check_loops(self) -> None:
        looped = self.recording.looped_channels()
        if not looped:
            return
        lines = []
        for name, period in looped.items():
            ch = self.recording.channels[name]
            dev = f" (device: {ch.device})" if ch.device else ""
            lines.append(f"{ch.display}{dev}: repeats every {period / ch.sampling_freq:.1f} s")
            self.log_msg(f"WARNING: {lines[-1]}. This is replayed demo data, not a live sensor.")
        box = QtWidgets.QMessageBox(
            QtWidgets.QMessageBox.Icon.Warning, "Replayed data detected",
            "These channels repeat exactly on a loop, so they come from a demo or playback "
            "device in the Noraxon profile, not from live sensors:\n\n" + "\n".join(lines)
            + "\n\nThey have been unticked, so the next recording leaves them out.",
            parent=self)
        box.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        box.open()  # non-blocking, so saving continues
        self.loop_warning = box
        self._uncheck(set(looped))

    def _save(self) -> None:
        prefix = self.txt_name.text().strip() or None
        try:
            files = self.recording.export(self.output_dir, prefix)
        except Exception as exc:
            self._error("Saving failed", exc)
            return
        for p in files:
            self.log_msg(f"Saved {p}")
        self.statusBar().showMessage(f"Saved {len(files)} files to {self.output_dir}", 10000)

    def _release_backend(self) -> None:
        if self.backend is not None:
            try:
                self.backend.close()
            except Exception:
                pass
        self.backend = None

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802 (Qt name)
        if self.state == "recording":
            answer = QtWidgets.QMessageBox.question(
                self, "Recording in progress", "Stop and save the recording before closing?")
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.stop_recording()
        self._release_backend()
        event.accept()


def default_output_dir() -> Path:
    return Path(os.path.expanduser("~")) / "Documents" / "Noraxon Recordings"
