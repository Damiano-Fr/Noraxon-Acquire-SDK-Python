import json
import os
import time

import pandas as pd
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6 import QtCore  # noqa: E402

from noraxon_recorder.gui import MainWindow  # noqa: E402
from noraxon_recorder.sim_backend import SimBackend  # noqa: E402

EMG_NAMES = [f"line.noraxon_g3_{s}" for s in ("240ec", "240ed", "240eb", "240ea")]
SEGMENTS = ["pelvis", "thigh.left", "shank.left"]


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


def _window(tmp_path, settings, **sim):
    sim.setdefault("seed", 0)
    sim.setdefault("drop_rate", 0)
    return MainWindow(lambda _h: SimBackend(**sim), "simulated device", tmp_path, settings)


def test_record_and_save_twice(app, tmp_path, settings):
    win = _window(tmp_path, settings, drop_rate=0.3)
    win.show()
    win.connect_device()
    assert win.state == "connected"
    # EMG and motion ticked by default, the IMU accelerometer lines are not.
    assert sorted(win.selected_channels()) == sorted(EMG_NAMES + SEGMENTS)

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


def test_my_sensors_only_and_names(app, tmp_path, settings):
    win = _window(tmp_path, settings)
    win.connect_device()
    win.btn_mine.click()
    assert sorted(win.selected_channels()) == sorted(EMG_NAMES)

    # Naming a sensor names its IMU lines too.
    win.table.set_label("line.noraxon_g3_240ec", "Biceps LT")
    labels = win.table.labels()
    assert labels["line.noraxon_g3_240ec.accel.x"] == "Biceps LT accel x"
    win.table.set_checked({"line.noraxon_g3_240ec.accel.z"}, True)

    win.txt_name.setText("named")
    win.start_recording()
    assert win.motion_plots.curves == {}
    assert len(win.analog_plots.curves) == 1
    _run_events(0.5)
    win.stop_recording()
    assert not (tmp_path / "named_motion.csv").exists()
    cols = pd.read_csv(tmp_path / "named_emg.csv").columns.tolist()
    assert cols == ["time", "Biceps LT", "line.noraxon_g3_240ed", "line.noraxon_g3_240eb",
                    "line.noraxon_g3_240ea"]
    assert pd.read_csv(tmp_path / "named_analog.csv").columns.tolist() == ["time", "Biceps LT accel z"]
    info = json.loads((tmp_path / "named_info.json").read_text(encoding="utf-8"))
    assert info["channels"][0]["label"] == "Biceps LT"

    # Reconnect: ticks and names are remembered.
    win.connect_device()
    assert len(win.selected_channels()) == 5
    assert win.table.labels()["line.noraxon_g3_240ec"] == "Biceps LT"
    win.close()


def test_looped_channels_are_flagged_and_unticked(app, tmp_path, settings):
    looped = {"pelvis": 0.3, "line.noraxon_g3_240ec": 0.3}
    win = _window(tmp_path, settings, looped=looped)
    win.connect_device()
    win.start_recording()
    _run_events(1.5)
    win.stop_recording()
    assert set(win.recording.looped_channels()) == set(looped)
    assert win.loop_warning is not None
    assert not set(looped) & set(win.selected_channels())
    assert len(win.selected_channels()) == 5
    win.close()
