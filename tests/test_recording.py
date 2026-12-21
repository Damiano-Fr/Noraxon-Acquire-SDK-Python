import json

import numpy as np
import pandas as pd

from noraxon_recorder.backend import ANALOG, EMG, MOTION, ChannelInfo
from noraxon_recorder.recording import GrowingArray, Recording, find_gaps, quaternion_w
from noraxon_recorder.sim_backend import SimBackend


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_find_gaps():
    mask = np.array([0, 1, 1, 0, 0, 1, 0, 1, 1, 1], dtype=bool)
    assert find_gaps(mask) == [(1, 2), (5, 1), (7, 3)]
    assert find_gaps(np.zeros(5, dtype=bool)) == []
    assert find_gaps(np.ones(3, dtype=bool)) == [(0, 3)]


def test_quaternion_w_is_unit():
    xyz = np.array([[0.0, 0.0, 0.0], [0.5, 0.5, 0.5], [0.6, 0.0, 0.8]])
    w = quaternion_w(xyz)
    np.testing.assert_allclose(w, [1.0, 0.5, 0.0], atol=1e-12)
    np.testing.assert_allclose(np.sum(xyz**2, axis=1) + w**2, 1.0)


def test_growing_array():
    g = GrowingArray(width=3, capacity=2)
    g.append(np.ones((5, 3)))
    g.append(np.zeros((1, 3)))
    assert len(g) == 6
    assert g.view().shape == (6, 3)
    assert g.tail(2).shape == (2, 3)


def _record(seconds=3.0, drop_rate=0.5):
    clock = FakeClock()
    sim = SimBackend(seed=1, drop_rate=drop_rate, clock=clock, unassigned=0)
    rec = Recording(sim.connect())
    sim.start()
    for i in range(int(round(seconds / 0.05))):
        clock.t = (i + 1) * 0.05
        rec.add(sim.poll())
    sim.stop()
    return sim, rec


def test_simulated_recording_recovers_all_gaps(tmp_path):
    sim, rec = _record()
    assert any(rec.loss_percent(n) > 0 for n in rec.channels)
    progress = []
    rec.recover(sim, lambda name, i, n: progress.append((name, i, n)))
    assert progress
    for name in rec.channels:
        assert rec.loss_after_recovery[name] == 0.0
    assert abs(rec.duration() - 3.0) < 0.01

    files = rec.export(tmp_path, prefix="t")
    names = sorted(p.name for p in files)
    assert names == ["t_emg.csv", "t_imu.csv", "t_info.json", "t_motion.csv"]

    emg = pd.read_csv(tmp_path / "t_emg.csv")
    assert list(emg.columns)[0] == "time"
    assert len(emg) == 6000
    assert emg["time"].iloc[1] == 1 / 2000

    motion = pd.read_csv(tmp_path / "t_motion.csv")
    assert len(motion) == 300
    q = motion[["pelvis-X", "pelvis-Y", "pelvis-Z", "pelvis-W"]].to_numpy()
    np.testing.assert_allclose(np.sum(q**2, axis=1), 1.0, atol=1e-9)

    info = json.loads((tmp_path / "t_info.json").read_text(encoding="utf-8"))
    assert {c["type"] for c in info["channels"]} == {EMG, ANALOG, MOTION}
    assert all(c["loss_after_recovery_pct"] == 0 for c in info["channels"])


def test_export_pads_unequal_lengths(tmp_path):
    rec = Recording([ChannelInfo("a", EMG, 10.0), ChannelInfo("b", EMG, 10.0)])
    rec.add({"a": np.arange(5.0), "b": np.arange(3.0)})
    rec.export(tmp_path, prefix="p")
    df = pd.read_csv(tmp_path / "p_emg.csv")
    assert len(df) == 5
    assert df["b"].isna().sum() == 2


def test_export_splits_channels_with_different_rates(tmp_path):
    rec = Recording([ChannelInfo("slow", EMG, 1000.0), ChannelInfo("fast", EMG, 2000.0)])
    rec.add({"slow": np.zeros(1000), "fast": np.zeros(2000)})
    names = sorted(p.name for p in rec.export(tmp_path, prefix="r"))
    assert names == ["r_emg_1000Hz.csv", "r_emg_2000Hz.csv", "r_info.json"]
    fast = pd.read_csv(tmp_path / "r_emg_2000Hz.csv")
    slow = pd.read_csv(tmp_path / "r_emg_1000Hz.csv")
    assert list(fast.columns) == ["time", "fast"] and list(slow.columns) == ["time", "slow"]
    # Both describe the same 1 s of recording.
    assert fast["time"].iloc[-1] == 1999 / 2000 and slow["time"].iloc[-1] == 999 / 1000


def test_find_repeat_period():
    from noraxon_recorder.recording import find_repeat_period

    rng = np.random.default_rng(0)
    loop = rng.standard_normal(3000)
    assert find_repeat_period(np.tile(loop, 4)) == 3000
    motion = np.tile(rng.standard_normal((500, 3)), (5, 1))
    assert find_repeat_period(motion) == 500
    assert find_repeat_period(rng.standard_normal(12000)) is None
    assert find_repeat_period(np.zeros(5000)) is None


def test_simulated_data_is_not_flagged_as_loop():
    _, rec = _record(seconds=3.0, drop_rate=0.0)
    assert rec.looped_channels() == {}


def test_rate_mismatch_detected():
    rec = Recording([ChannelInfo("ok", EMG, 2000.0), ChannelInfo("wrong", EMG, 4000.0)])
    rec.add({"ok": np.zeros(20000), "wrong": np.zeros(20000)})
    rec.wall_seconds = 10.0
    assert rec.rate_mismatches() == {"wrong": 2000.0}
    rec.wall_seconds = 2.0  # too short to judge
    assert rec.rate_mismatches() == {}


def test_labels_become_csv_columns(tmp_path):
    chans = [ChannelInfo("line.a", EMG, 10.0, label="Biceps LT"),
             ChannelInfo("line.b", EMG, 10.0, label="Biceps LT"),
             ChannelInfo("line.c", EMG, 10.0),
             ChannelInfo("pelvis", MOTION, 10.0, label="Pelvis")]
    rec = Recording(chans)
    rec.add({"line.a": np.zeros(3), "line.b": np.zeros(3), "line.c": np.zeros(3),
             "pelvis": np.zeros((3, 3))})
    rec.export(tmp_path, prefix="l")
    assert pd.read_csv(tmp_path / "l_emg.csv").columns.tolist() == [
        "time", "Biceps LT", "Biceps LT (line.b)", "line.c"]
    assert pd.read_csv(tmp_path / "l_motion.csv").columns.tolist()[1:] == [
        "Pelvis-X", "Pelvis-Y", "Pelvis-Z", "Pelvis-W"]
    info = json.loads((tmp_path / "l_info.json").read_text(encoding="utf-8"))
    assert info["channels"][0]["name"] == "line.a" and info["channels"][0]["label"] == "Biceps LT"


def test_markers_export(tmp_path):
    from datetime import datetime

    rec = Recording([ChannelInfo("a", EMG, 10.0)])
    rec.add({"a": np.zeros(50)})
    rec.add_marker(1.23456, "  start squat ", datetime(2026, 12, 21, 11, 0, 0, 500000))
    rec.add_marker(3.5, "stop, then rest")
    files = rec.export(tmp_path, prefix="m")
    assert tmp_path / "m_markers.csv" in files
    df = pd.read_csv(tmp_path / "m_markers.csv")
    assert df.columns.tolist() == ["time", "clock", "text"]
    assert df["time"].tolist() == [1.2346, 3.5]
    assert df["text"].tolist() == ["start squat", "stop, then rest"]
    assert df["clock"][0] == "2026-12-21T11:00:00.500"
    assert json.loads((tmp_path / "m_info.json").read_text(encoding="utf-8"))["markers"] == 2


def test_no_markers_file_without_markers(tmp_path):
    rec = Recording([ChannelInfo("a", EMG, 10.0)])
    rec.add({"a": np.zeros(5)})
    rec.export(tmp_path, prefix="n")
    assert not (tmp_path / "n_markers.csv").exists()
