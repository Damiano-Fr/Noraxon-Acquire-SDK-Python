"""In-memory storage of a recording, gap recovery and CSV export."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from .backend import ANALOG, EMG, MOTION, AcquisitionBackend, ChannelInfo, ProgressCallback


class GrowingArray:
    """Append-only array with amortised O(1) appends and cheap tail views."""

    def __init__(self, width: int = 1, capacity: int = 4096) -> None:
        self._width = width
        shape = (capacity,) if width == 1 else (capacity, width)
        self._data = np.empty(shape, dtype=np.float64)
        self._n = 0

    def __len__(self) -> int:
        return self._n

    def append(self, values: np.ndarray) -> None:
        values = np.asarray(values, dtype=np.float64)
        n = len(values)
        if self._n + n > len(self._data):
            new_cap = max(len(self._data) * 2, self._n + n)
            shape = (new_cap,) if self._width == 1 else (new_cap, self._width)
            grown = np.empty(shape, dtype=np.float64)
            grown[: self._n] = self._data[: self._n]
            self._data = grown
        self._data[self._n : self._n + n] = values
        self._n += n

    def view(self) -> np.ndarray:
        return self._data[: self._n]

    def tail(self, n: int) -> np.ndarray:
        return self._data[max(0, self._n - n) : self._n]


def find_gaps(nan_mask: np.ndarray) -> list[tuple[int, int]]:
    """Return (start, length) of each run of True values in ``nan_mask``."""
    mask = np.asarray(nan_mask, dtype=bool)
    if not mask.any():
        return []
    padded = np.concatenate(([False], mask, [False]))
    edges = np.flatnonzero(np.diff(padded.astype(np.int8)))
    starts, ends = edges[::2], edges[1::2]
    return [(int(s), int(e - s)) for s, e in zip(starts, ends)]


def quaternion_w(xyz: np.ndarray) -> np.ndarray:
    """Scalar part of a unit quaternion from its vector part (W >= 0 convention).

    The Noraxon example used 1 - sqrt(x²+y²+z²), which is not a unit
    quaternion; the correct relation is W = sqrt(1 - (x²+y²+z²)).
    """
    xyz = np.asarray(xyz, dtype=np.float64)
    return np.sqrt(np.clip(1.0 - np.sum(xyz**2, axis=-1), 0.0, None))


def find_repeat_period(signal: np.ndarray, block: int = 200, min_repeats: int = 2) -> int | None:
    """Detect a signal that replays the same samples on a loop.

    Live sensor data never repeats exactly, but demo or playback devices do.
    Takes a block of samples from the start of the recording and looks for
    exact copies of it later on. Returns the loop length in samples, or None.
    """
    x = np.asarray(signal, dtype=np.float64)
    if x.ndim > 1:
        x = x[:, 0]
    block = max(20, min(block, len(x) // 10))
    start = min(len(x) // 20, 1000)
    ref = x[start : start + block]
    if len(ref) < block or np.isnan(ref).any() or np.ptp(ref) == 0:
        return None
    candidates = np.flatnonzero(x[start + 1 : len(x) - block + 1] == ref[0]) + start + 1
    hits = [int(i) for i in candidates if np.array_equal(x[i : i + block], ref)]
    if len(hits) < min_repeats:
        return None
    periods = np.diff([start] + hits)
    return int(periods[0]) if np.all(periods == periods[0]) else None


@dataclass
class Marker:
    time_s: float  # seconds from the start of the recording, same scale as the CSV time column
    clock: datetime  # computer clock when the marker was placed
    text: str


class Recording:
    def __init__(self, channels: list[ChannelInfo]) -> None:
        self.channels = {c.name: c for c in channels}
        self.data = {c.name: GrowingArray(c.width) for c in channels}
        self.started_at = datetime.now()
        self.loss_before_recovery: dict[str, float] = {}
        self.loss_after_recovery: dict[str, float] = {}
        self.wall_seconds: float | None = None  # real time between Start and Stop
        self.markers: list[Marker] = []
        # CSV column per channel: the user's label, made unique if two channels share one.
        self.column_names: dict[str, str] = {}
        used: set[str] = set()
        for c in channels:
            col = c.display if c.display not in used else f"{c.display} ({c.name})"
            used.add(col)
            self.column_names[c.name] = col

    def rate_mismatches(self, tolerance: float = 0.15, min_seconds: float = 5.0) -> dict[str, float]:
        """Channels whose sample count does not fit the reported sampling rate.

        Returns channel -> effective rate (samples per wall-clock second) for
        channels off by more than ``tolerance``. This catches a device that
        reports one rate (e.g. 4000 Hz) while delivering another (e.g. 2000 Hz).
        """
        if not self.wall_seconds or self.wall_seconds < min_seconds:
            return {}
        out = {}
        for name, c in self.channels.items():
            effective = len(self.data[name]) / self.wall_seconds
            if c.sampling_freq and abs(effective / c.sampling_freq - 1) > tolerance:
                out[name] = effective
        return out

    def add(self, chunk: dict[str, np.ndarray]) -> None:
        for name, values in chunk.items():
            if name in self.data:
                self.data[name].append(values)

    def duration(self) -> float:
        return max((len(self.data[n]) / c.sampling_freq for n, c in self.channels.items()),
                   default=0.0)

    def _nan_mask(self, name: str) -> np.ndarray:
        arr = self.data[name].view()
        return np.isnan(arr) if arr.ndim == 1 else np.isnan(arr).any(axis=1)

    def loss_percent(self, name: str) -> float:
        mask = self._nan_mask(name)
        return 100.0 * mask.mean() if len(mask) else 0.0

    def add_marker(self, time_s: float, text: str, clock: datetime | None = None) -> Marker:
        marker = Marker(round(float(time_s), 4), clock or datetime.now(), text.strip())
        self.markers.append(marker)
        return marker

    def looped_channels(self) -> dict[str, int]:
        """Channels whose data repeats exactly, mapped to the loop length in samples."""
        out = {}
        for name in self.channels:
            period = find_repeat_period(self.data[name].view())
            if period:
                out[name] = period
        return out

    def recover(self, backend: AcquisitionBackend, progress: ProgressCallback | None = None) -> None:
        """Fill NaN gaps with samples fetched from the sensors after the device stopped."""
        for name in self.channels:
            self.loss_before_recovery[name] = self.loss_percent(name)
            gaps = find_gaps(self._nan_mask(name))
            arr = self.data[name].view()
            for i, (start, length) in enumerate(gaps):
                values = backend.recover(name, start, length)
                if values is not None and len(values) == length:
                    arr[start : start + length] = values
                if progress:
                    progress(name, i + 1, len(gaps))
            self.loss_after_recovery[name] = self.loss_percent(name)

    def _frame(self, chans: list[ChannelInfo]) -> pd.DataFrame:
        """Table of channels that share one sampling rate and type."""
        kind = chans[0].kind
        n = max(len(self.data[c.name]) for c in chans)
        fs = chans[0].sampling_freq
        cols: dict[str, np.ndarray] = {"time": np.arange(n) / fs}
        for c in chans:
            arr = self.data[c.name].view()
            pad = n - len(arr)
            col = self.column_names[c.name]
            if kind != MOTION:
                cols[col] = np.pad(arr, (0, pad), constant_values=np.nan)
            else:
                arr = np.pad(arr, ((0, pad), (0, 0)), constant_values=np.nan)
                for j, axis in enumerate("XYZ"):
                    cols[f"{col}-{axis}"] = arr[:, j]
                cols[f"{col}-W"] = np.where(np.isnan(arr[:, 0]), np.nan, quaternion_w(arr))
        return pd.DataFrame(cols)

    def export(self, folder: str | Path, prefix: str | None = None) -> list[Path]:
        """Write CSVs plus a JSON summary. Returns the written paths.

        One CSV per signal type (``<prefix>_emg.csv``, ``<prefix>_motion.csv``).
        Channels of one type that run at different sampling rates (e.g. sensors
        of two hardware generations in one profile) cannot share a time column,
        so they go to separate files named by rate, e.g. ``<prefix>_emg_2000Hz.csv``.
        """
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        prefix = prefix or self.started_at.strftime("recording_%Y%m%d_%H%M%S")
        written: list[Path] = []
        for kind, label in ((EMG, "emg"), (ANALOG, "imu"), (MOTION, "motion")):
            by_rate: dict[float, list[ChannelInfo]] = {}
            for c in self.channels.values():
                if c.kind == kind:
                    by_rate.setdefault(c.sampling_freq, []).append(c)
            for fs, chans in sorted(by_rate.items(), reverse=True):
                suffix = label if len(by_rate) == 1 else f"{label}_{fs:g}Hz"
                path = folder / f"{prefix}_{suffix}.csv"
                self._frame(chans).to_csv(path, index=False)
                written.append(path)
        meta = {
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "duration_s": round(self.duration(), 3),
            "wall_clock_s": round(self.wall_seconds, 3) if self.wall_seconds else None,
            "channels": [
                {
                    "name": c.name,
                    "label": c.label,
                    "column": self.column_names[c.name],
                    "type": c.kind,
                    "sampling_freq_hz": c.sampling_freq,
                    "units": c.units,
                    "device": c.device,
                    "samples": len(self.data[c.name]),
                    "effective_freq_hz": round(len(self.data[c.name]) / self.wall_seconds, 1) if self.wall_seconds else None,
                    "loss_before_recovery_pct": round(self.loss_before_recovery.get(c.name, self.loss_percent(c.name)), 4),
                    "loss_after_recovery_pct": round(self.loss_percent(c.name), 4),
                }
                for c in self.channels.values()
            ],
        }
        if self.markers:
            path = folder / f"{prefix}_markers.csv"
            pd.DataFrame({
                "time": [m.time_s for m in self.markers],
                "clock": [m.clock.isoformat(timespec="milliseconds") for m in self.markers],
                "text": [m.text for m in self.markers],
            }).to_csv(path, index=False)
            written.append(path)
        meta["markers"] = len(self.markers)
        path = folder / f"{prefix}_info.json"
        path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        written.append(path)
        return written
