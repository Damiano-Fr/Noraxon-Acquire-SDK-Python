"""Desktop recorder: connect to Noraxon sensors, watch signals live, save CSVs."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Callable

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from .backend import EMG, MOTION, AcquisitionBackend, ChannelInfo
from .recording import Recording, quaternion_w

POLL_MS = 40
MAX_DISPLAY_POINTS = 2500
QUAT_COLORS = {"X": "#e45756", "Y": "#54a24b", "Z": "#4c78a8", "W": "#b0b0b0"}


class LivePlots(QtWidgets.QWidget):
    """Stacked scrolling plots, one per channel, sharing the time axis."""

    def __init__(self, kind: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.kind = kind
        self.layout_widget = pg.GraphicsLayoutWidget()
        self.layout_widget.setBackground("w")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.layout_widget)
        self.curves: dict[str, dict[str, pg.PlotDataItem]] = {}
        self.channels: list[ChannelInfo] = []

    def set_channels(self, channels: list[ChannelInfo]) -> None:
        self.layout_widget.clear()
        self.curves.clear()
        self.channels = [c for c in channels if c.kind == self.kind]
        first = None
        for row, ch in enumerate(self.channels):
            plot = self.layout_widget.addPlot(row=row, col=0)
            plot.showGrid(x=True, y=True, alpha=0.2)
            plot.setLabel("left", ch.name, units=None)
            plot.setMenuEnabled(False)
            plot.setMouseEnabled(x=False, y=True)
            if self.kind == EMG:
                plot.setLabel("left", f"{ch.name} (µV)")
                self.curves[ch.name] = {"": plot.plot(pen=pg.mkPen("#4c78a8", width=1))}
            else:
                plot.setYRange(-1.05, 1.05)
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
            if self.kind == EMG:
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
        self.chk_emg = QtWidgets.QCheckBox("EMG")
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
        self.lst_channels = QtWidgets.QListWidget()
        self.lst_channels.setToolTip("Tick the channels to record. Your choice is remembered.")
        self.lst_channels.setMinimumHeight(160)
        self.lst_channels.itemChanged.connect(self._channel_toggled)
        src_l.addWidget(self.lst_channels)
        sel_row = QtWidgets.QHBoxLayout()
        self.btn_all = QtWidgets.QPushButton("All")
        self.btn_none = QtWidgets.QPushButton("None")
        self.btn_all.clicked.connect(lambda: self._check_all(True))
        self.btn_none.clicked.connect(lambda: self._check_all(False))
        sel_row.addWidget(self.btn_all)
        sel_row.addWidget(self.btn_none)
        src_l.addLayout(sel_row)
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
        self.emg_plots = LivePlots(EMG)
        self.motion_plots = LivePlots(MOTION)
        self.tabs.addTab(self.emg_plots, "EMG")
        self.tabs.addTab(self.motion_plots, "Motion")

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
        for w in (self.lst_channels, self.btn_all, self.btn_none):
            w.setEnabled(state == "connected")
        self.btn_stop.setEnabled(state == "recording")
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
            self.channels = self.backend.connect(self.chk_emg.isChecked(), self.chk_motion.isChecked())
        except Exception as exc:
            self._release_backend()
            self._set_state("disconnected")
            self.lbl_channels.setText("Not connected")
            self._error("Connection failed", exc)
            return
        devices = self.backend.device_summary()
        if devices:
            self.log_msg("Devices in the Noraxon profile: " + "; ".join(devices))
        excluded = self._excluded()
        self.lst_channels.blockSignals(True)
        self.lst_channels.clear()
        for c in self.channels:
            where = f", device: {c.device}" if c.device else ""
            self.log_msg(f"Channel {c.name} ({c.kind}{where})")
            label = f"{'EMG' if c.kind == EMG else 'Motion'} · {c.name}"
            item = QtWidgets.QListWidgetItem(label)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, c.name)
            item.setToolTip(c.device or c.name)
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.CheckState.Unchecked if c.name in excluded
                               else QtCore.Qt.CheckState.Checked)
            self.lst_channels.addItem(item)
        self.lst_channels.blockSignals(False)
        self._update_channel_label()
        if excluded & {c.name for c in self.channels}:
            self.log_msg("Channels you unticked last time are unticked again.")
        self._set_state("connected")

    # -- channel selection ---------------------------------------------------
    def _excluded(self) -> set[str]:
        value = self.settings.value("excluded_channels", [])
        if isinstance(value, str):
            value = [value] if value else []
        return set(value or [])

    def _set_excluded(self, names: set[str]) -> None:
        self.settings.setValue("excluded_channels", sorted(names))

    def _items(self):
        return [self.lst_channels.item(i) for i in range(self.lst_channels.count())]

    def selected_channels(self) -> list[str]:
        return [it.data(QtCore.Qt.ItemDataRole.UserRole) for it in self._items()
                if it.checkState() == QtCore.Qt.CheckState.Checked]

    def _check_all(self, on: bool) -> None:
        state = QtCore.Qt.CheckState.Checked if on else QtCore.Qt.CheckState.Unchecked
        for it in self._items():
            it.setCheckState(state)

    def _channel_toggled(self, item: QtWidgets.QListWidgetItem) -> None:
        name = item.data(QtCore.Qt.ItemDataRole.UserRole)
        excluded = self._excluded()
        if item.checkState() == QtCore.Qt.CheckState.Checked:
            excluded.discard(name)
        else:
            excluded.add(name)
        self._set_excluded(excluded)
        self._update_channel_label()

    def _uncheck(self, names: set[str]) -> None:
        for it in self._items():
            if it.data(QtCore.Qt.ItemDataRole.UserRole) in names:
                it.setCheckState(QtCore.Qt.CheckState.Unchecked)

    def _update_channel_label(self, active: list[ChannelInfo] | None = None) -> None:
        chosen = set(self.selected_channels())
        chans = [c for c in (active or self.channels) if c.name in chosen]
        n_emg = sum(c.kind == EMG for c in chans)
        n_mot = sum(c.kind == MOTION for c in chans)
        text = f"{n_emg} EMG, {n_mot} motion channel(s) selected of {len(self.channels)}"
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
        self.emg_plots.set_channels(active)
        self.motion_plots.set_channels(active)
        if not any(c.kind == EMG for c in active):
            self.tabs.setCurrentWidget(self.motion_plots)
        elif not any(c.kind == MOTION for c in active):
            self.tabs.setCurrentWidget(self.emg_plots)
        self._update_channel_label(active)
        for c in active:
            self.log_msg(f"Recording {c.name} at {c.sampling_freq:g} Hz")
        self.recording = Recording(active)
        self._t_start = time.monotonic()
        self.lbl_loss.setText("")
        self._set_state("recording")
        self.timer.start()
        self.log_msg("Recording started")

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
        self.emg_plots.update_from(self.recording, window)
        self.motion_plots.update_from(self.recording, window)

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
            lines.append(f"{name}{dev}: repeats every {period / ch.sampling_freq:.1f} s")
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
