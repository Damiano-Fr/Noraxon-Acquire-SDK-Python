"""Desktop recorder: connect to Noraxon sensors, watch signals live, save CSVs."""

from __future__ import annotations

import os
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
                 output_dir: Path) -> None:
        super().__init__()
        self.setWindowTitle(f"Noraxon Recorder ({mode_label})")
        self.resize(1200, 800)
        self._factory = backend_factory
        self.backend: AcquisitionBackend | None = None
        self.channels: list[ChannelInfo] = []
        self.recording: Recording | None = None
        self.output_dir = output_dir

        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self._tick)

        self._build_ui(mode_label)
        self._set_state("disconnected")

    # -- UI ----------------------------------------------------------------
    def _build_ui(self, mode_label: str) -> None:
        side = QtWidgets.QWidget()
        side.setFixedWidth(260)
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
        self.emg_plots.set_channels(self.channels)
        self.motion_plots.set_channels(self.channels)
        n_emg = sum(c.kind == EMG for c in self.channels)
        n_mot = sum(c.kind == MOTION for c in self.channels)
        rates = sorted({f"{c.sampling_freq:g} Hz" for c in self.channels})
        self.lbl_channels.setText(f"{n_emg} EMG, {n_mot} motion sensor(s)\nRate: {', '.join(rates)}")
        devices = self.backend.device_summary()
        if devices:
            self.log_msg("Devices in the Noraxon profile: " + "; ".join(devices))
        for c in self.channels:
            where = f", device: {c.device}" if c.device else ""
            self.log_msg(f"Channel {c.name} ({c.kind}, {c.sampling_freq:g} Hz{where})")
        if n_emg == 0 and n_mot:
            self.tabs.setCurrentWidget(self.motion_plots)
        self._set_state("connected")

    def start_recording(self) -> None:
        assert self.backend is not None
        try:
            self.backend.start()
        except Exception as exc:
            self._error("Could not start", exc)
            return
        self.recording = Recording(self.channels)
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
        self.log_msg(f"Recording stopped after {self.recording.duration():.1f} s")
        self._recover()
        self._check_loops()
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
        QtWidgets.QMessageBox.warning(
            self, "Replayed data detected",
            "These channels repeat exactly on a loop, so they come from a demo or playback "
            "device in the Noraxon profile, not from live sensors:\n\n" + "\n".join(lines)
            + "\n\nRemove that device in the Noraxon hardware setup and connect again.")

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
