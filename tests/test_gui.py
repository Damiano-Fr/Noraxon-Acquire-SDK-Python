import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from noraxon_recorder.gui import MainWindow  # noqa: E402
from noraxon_recorder.sim_backend import SimBackend  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _run_events(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QtWidgets.QApplication.processEvents()
        time.sleep(0.01)


def test_record_and_save_twice(app, tmp_path):
    win = MainWindow(lambda _h: SimBackend(seed=0, drop_rate=0.3), "simulated device", tmp_path)
    win.show()
    win.connect_device()
    assert win.state == "connected"
    assert len(win.emg_plots.curves) == 4 and len(win.motion_plots.curves) == 3

    for name in ("first", "second"):
        win.txt_name.setText(name)
        win.start_recording()
        assert win.state == "recording"
        _run_events(1.0)
        assert win.recording.duration() > 0.5
        win.stop_recording()
        assert win.state == "connected"
        for suffix in ("emg.csv", "motion.csv", "info.json"):
            assert (tmp_path / f"{name}_{suffix}").exists()
        assert all(win.recording.loss_percent(n) == 0 for n in win.recording.channels)
    win.close()
