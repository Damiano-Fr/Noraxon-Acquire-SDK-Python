import os
import time

import pandas as pd
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6 import QtCore  # noqa: E402

from noraxon_recorder.gui import MainWindow  # noqa: E402
from noraxon_recorder.sim_backend import SimBackend  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def settings(tmp_path):
    return QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.Format.IniFormat)


def _run_events(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QtWidgets.QApplication.processEvents()
        time.sleep(0.01)


def _set_checked(win, name, on):
    for it in win._items():
        if it.data(QtCore.Qt.ItemDataRole.UserRole) == name:
            it.setCheckState(QtCore.Qt.CheckState.Checked if on else QtCore.Qt.CheckState.Unchecked)


def test_record_and_save_twice(app, tmp_path, settings):
    win = MainWindow(lambda _h: SimBackend(seed=0, drop_rate=0.3), "simulated device", tmp_path,
                     settings)
    win.show()
    win.connect_device()
    assert win.state == "connected"
    assert len(win.selected_channels()) == 7

    for name in ("first", "second"):
        win.txt_name.setText(name)
        win.start_recording()
        assert win.state == "recording"
        assert len(win.emg_plots.curves) == 4 and len(win.motion_plots.curves) == 3
        _run_events(1.0)
        assert win.recording.duration() > 0.5
        win.stop_recording()
        assert win.state == "connected"
        for suffix in ("emg.csv", "motion.csv", "info.json"):
            assert (tmp_path / f"{name}_{suffix}").exists()
        assert all(win.recording.loss_percent(n) == 0 for n in win.recording.channels)
    win.close()


def test_channel_selection_is_used_and_remembered(app, tmp_path, settings):
    win = MainWindow(lambda _h: SimBackend(seed=0, drop_rate=0), "simulated device", tmp_path,
                     settings)
    win.connect_device()
    _set_checked(win, "Rectus femoris LT", False)
    for seg in ("pelvis", "thigh.left", "shank.left"):
        _set_checked(win, seg, False)
    win.txt_name.setText("sel")
    win.start_recording()
    assert set(win.emg_plots.curves) == {"Rectus femoris RT", "Biceps femoris LT", "Biceps femoris RT"}
    assert win.motion_plots.curves == {}
    _run_events(0.5)
    win.stop_recording()
    assert not (tmp_path / "sel_motion.csv").exists()
    cols = pd.read_csv(tmp_path / "sel_emg.csv").columns.tolist()
    assert cols == ["time", "Rectus femoris RT", "Biceps femoris LT", "Biceps femoris RT"]

    win.connect_device()  # reconnect: the unticked channels stay unticked
    assert len(win.selected_channels()) == 3
    win.close()


def test_looped_channels_are_flagged_and_unticked(app, tmp_path, settings):
    looped = {"pelvis": 0.3, "Rectus femoris LT": 0.3}
    win = MainWindow(lambda _h: SimBackend(seed=0, drop_rate=0, looped=looped),
                     "simulated device", tmp_path, settings)
    win.connect_device()
    win.start_recording()
    _run_events(1.5)
    win.stop_recording()
    assert set(win.recording.looped_channels()) == set(looped)
    assert win.loop_warning is not None
    assert not set(looped) & set(win.selected_channels())
    assert len(win.selected_channels()) == 5
    win.close()
