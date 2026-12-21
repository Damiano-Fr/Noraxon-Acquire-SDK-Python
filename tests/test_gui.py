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


NAMES = {"240ec": "Forearm Lx", "240ed": "Forearm Dx", "240eb": "Biceps"}


def _window(tmp_path, settings, **sim):
    sim.setdefault("seed", 0)
    sim.setdefault("sensor_names", NAMES)
    sim.setdefault("drop_rate", 0)
    return MainWindow(lambda _h: SimBackend(**sim), "simulated device", tmp_path, settings)


def test_record_and_save_twice(app, tmp_path, settings):
    win = _window(tmp_path, settings, drop_rate=0.3)
    win.show()
    win.connect_device()
    assert win.state == "connected"
    # Motion segments and generic lines have no sensor, so they are hidden; IMU starts unticked.
    assert sorted(win.selected_channels()) == sorted(EMG_NAMES)
    assert not any(c.name.startswith("line.1") or c.name in SEGMENTS for c in win.table.channels)
    win.chk_unassigned.setChecked(True)
    assert sorted(win.selected_channels()) == sorted(EMG_NAMES + SEGMENTS + ["line.1", "line.2"])
    win.btn_none.click()
    win.chk_unassigned.setChecked(False)
    win.btn_mine.click()
    win.table.set_checked(set(SEGMENTS), True)  # hidden: has no effect
    assert sorted(win.selected_channels()) == sorted(EMG_NAMES)

    for name in ("first", "second"):
        win.txt_name.setText(name)
        win.start_recording()
        assert win.state == "recording"
        assert len(win.emg_plots.curves) == 4 and win.motion_plots.curves == {}
        _run_events(1.0)
        assert win.recording.duration() > 0.5
        win.stop_recording()
        assert win.state == "connected"
        for suffix in ("emg.csv", "info.json"):
            assert (tmp_path / f"{name}_{suffix}").exists()
        assert all(win.recording.loss_percent(n) == 0 for n in win.recording.channels)
    win.close()


def test_names_types_and_my_sensors(app, tmp_path, settings):
    win = _window(tmp_path, settings)
    win.connect_device()
    labels = win.table.labels()
    # Names come from the hardware setup; IMU lines are named after their sensor.
    assert labels["line.noraxon_g3_240ec"] == "Forearm Lx"
    assert labels["line.noraxon_g3_240ea"] == ""  # no name in the setup
    assert labels["line.noraxon_g3_240eb.ax"] == "Biceps Acc X"
    assert labels["line.noraxon_g3_240eb.gz"] == "Biceps Gyro Z"
    types = {c.name: c.type_label for c in win.table.channels}
    assert types["line.noraxon_g3_240eb.ax"] == "Acc"
    assert types["line.noraxon_g3_240eb.gy"] == "Gyro"
    assert types["line.noraxon_g3_240eb.mx"] == "Mag"

    # A name typed in the app wins and renames the sensor's IMU lines.
    win.table.set_label("line.noraxon_g3_240ec", "Biceps LT")
    assert win.table.labels()["line.noraxon_g3_240ec.ax"] == "Biceps LT Acc X"
    win.btn_mine.click()
    win.table.set_checked({"line.noraxon_g3_240ec.az"}, True)

    win.txt_name.setText("named")
    win.start_recording()
    assert len(win.analog_plots.curves) == 1
    _run_events(0.5)
    win.stop_recording()
    cols = pd.read_csv(tmp_path / "named_emg.csv").columns.tolist()
    assert cols == ["time", "Biceps LT", "Forearm Dx", "Biceps", "line.noraxon_g3_240ea"]
    assert pd.read_csv(tmp_path / "named_imu.csv").columns.tolist() == ["time", "Biceps LT Acc Z"]
    info = json.loads((tmp_path / "named_info.json").read_text(encoding="utf-8"))
    assert info["channels"][0]["name"] == "line.noraxon_g3_240ec"

    # Reconnect: ticks and typed names are remembered; clearing a name restores the setup name.
    win.connect_device()
    assert len(win.selected_channels()) == 5
    assert win.table.labels()["line.noraxon_g3_240ec"] == "Biceps LT"
    win.table.set_label("line.noraxon_g3_240ec", "")
    assert win.table.labels()["line.noraxon_g3_240ec"] == "Forearm Lx"
    assert win.table.labels()["line.noraxon_g3_240ec.ax"] == "Forearm Lx Acc X"
    win.close()


def test_setup_rename_shows_up_on_reconnect(app, tmp_path, settings):
    win = _window(tmp_path, settings)
    win.connect_device()
    assert win.table.labels()["line.noraxon_g3_240eb"] == "Biceps"
    win._factory = lambda _h: SimBackend(seed=0, sensor_names={"240eb": "Triceps"})
    win.connect_device()
    assert win.table.labels()["line.noraxon_g3_240eb"] == "Triceps"
    win.close()


def test_looped_channels_are_flagged_and_unticked(app, tmp_path, settings):
    looped = {"line.noraxon_g3_240ed": 0.3, "line.noraxon_g3_240ec": 0.3}
    win = _window(tmp_path, settings, looped=looped)
    win.connect_device()
    win.start_recording()
    _run_events(1.5)
    win.stop_recording()
    assert set(win.recording.looped_channels()) == set(looped)
    assert win.loop_warning is not None
    assert not set(looped) & set(win.selected_channels())
    assert len(win.selected_channels()) == 2
    win.close()


def test_markers_and_y_scale(app, tmp_path, settings):
    win = _window(tmp_path, settings)
    win.connect_device()
    assert not win.btn_marker.isEnabled()
    win.txt_name.setText("mk")
    win.start_recording()
    _run_events(0.4)
    win.txt_marker.setText("lift")
    win.btn_marker.click()
    _run_events(0.3)
    win.add_marker()  # no text is fine
    assert len(win.emg_plots.marker_lines) == 2 * len(win.emg_plots.plots)

    # Fixed range applies to every EMG plot; dynamic turns autoscale back on.
    win.emg_plots.set_fixed_range(300)
    for plot in win.emg_plots.plots:
        assert plot.viewRange()[1] == pytest.approx([-300, 300])
        assert not plot.getViewBox().autoRangeEnabled()[1]
    win.emg_plots.set_dynamic(True)
    assert all(p.getViewBox().autoRangeEnabled()[1] for p in win.emg_plots.plots)
    win.emg_plots.set_fixed_range(250)

    win.stop_recording()
    df = pd.read_csv(tmp_path / "mk_markers.csv")
    assert df["text"].fillna("").tolist() == ["lift", ""]
    assert 0.3 < df["time"][0] < df["time"][1] < 2.0

    # Scale choice is remembered by a new window.
    win2 = _window(tmp_path, settings)
    assert not win2.emg_plots.chk_auto.isChecked()
    assert win2.emg_plots.spin_range.value() == 250
    win.close()
    win2.close()
