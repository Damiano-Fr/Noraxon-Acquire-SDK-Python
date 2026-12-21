"""Simulated Noraxon device for developing and demoing the app without hardware."""

from __future__ import annotations

import time
from typing import Callable

import numpy as np

from .backend import EMG, MOTION, AcquisitionBackend, ChannelInfo

DEFAULT_EMG = ["Rectus femoris LT", "Rectus femoris RT", "Biceps femoris LT", "Biceps femoris RT"]
DEFAULT_SEGMENTS = ["pelvis", "thigh.left", "shank.left"]


class SimBackend(AcquisitionBackend):
    """Generates EMG bursts and slowly rotating segment orientations.

    ``drop_rate`` is the chance, per poll, that a block of samples on one
    channel arrives as NaN (as with wireless packet loss). The true values stay
    available through recover(), like the sensors' on-board memory.
    """

    def __init__(self, emg_names: list[str] | None = None, segments: list[str] | None = None,
                 emg_freq: float = 2000.0, motion_freq: float = 100.0, drop_rate: float = 0.03,
                 seed: int | None = None, clock: Callable[[], float] = time.monotonic,
                 looped: dict[str, float] | None = None) -> None:
        self._emg_names = DEFAULT_EMG if emg_names is None else emg_names
        self._segments = DEFAULT_SEGMENTS if segments is None else segments
        self._freq = {EMG: emg_freq, MOTION: motion_freq}
        self._drop_rate = drop_rate
        self._rng = np.random.default_rng(seed)
        self._clock = clock
        self._t0: float | None = None
        self._sent: dict[str, int] = {}
        self._truth: dict[str, list[np.ndarray]] = {}
        self._stopped = False
        # Channels that replay a fixed recording, like a demo device: name -> loop length (s).
        self._looped = looped or {}
        self._loops: dict[str, np.ndarray] = {}
        self.channels: list[ChannelInfo] = []

    def connect(self, include_emg: bool = True, include_motion: bool = True) -> list[ChannelInfo]:
        self.channels = []
        if include_emg:
            self.channels += [ChannelInfo(n, EMG, self._freq[EMG], "µV", device="Simulated EMG") for n in self._emg_names]
        if include_motion:
            self.channels += [ChannelInfo(s, MOTION, self._freq[MOTION], "quaternion",
                                          device="Simulated motion")
                              for s in self._segments]
        if not self.channels:
            raise RuntimeError("No channels selected.")
        self._available = list(self.channels)
        return self.channels

    def select(self, names: list[str]) -> list[ChannelInfo]:
        chosen = [c for c in self._available if c.name in names]
        if not chosen:
            raise RuntimeError("Select at least one channel.")
        self.channels = chosen
        return self.channels

    def start(self) -> None:
        self._t0 = self._clock()
        self._stopped = False
        self._sent = {c.name: 0 for c in self.channels}
        self._truth = {c.name: [] for c in self.channels}

    # -- signal models ----------------------------------------------------
    def _emg(self, idx: int, n0: int, n: int, fs: float) -> np.ndarray:
        t = (n0 + np.arange(n)) / fs
        # Alternating ~1 s contractions, phase-shifted per channel.
        envelope = 20 + 180 * np.clip(np.sin(2 * np.pi * 0.5 * t + idx * np.pi / 2), 0, None) ** 2
        return envelope * self._rng.standard_normal(n)

    def _quat(self, idx: int, n0: int, n: int, fs: float) -> np.ndarray:
        t = (n0 + np.arange(n)) / fs
        angle = np.deg2rad(30 + 10 * idx) * np.sin(2 * np.pi * 0.5 * t + idx)
        axis = np.array([1.0, 0.3 * idx, 0.2])
        axis /= np.linalg.norm(axis)
        return np.sin(angle / 2)[:, None] * axis[None, :]  # vector part only, like the SDK

    def poll(self) -> dict[str, np.ndarray]:
        if self._t0 is None or self._stopped:
            return {}
        elapsed = self._clock() - self._t0
        out: dict[str, np.ndarray] = {}
        counters = {EMG: 0, MOTION: 0}
        for ch in self.channels:
            idx = counters[ch.kind]
            counters[ch.kind] += 1
            target = int(elapsed * ch.sampling_freq + 1e-6)
            n0 = self._sent[ch.name]
            n = target - n0
            if n <= 0:
                continue
            fn = self._emg if ch.kind == EMG else self._quat
            if ch.name in self._looped:
                loop = self._loops.get(ch.name)
                if loop is None:
                    length = int(self._looped[ch.name] * ch.sampling_freq)
                    loop = self._loops[ch.name] = fn(idx, 0, length, ch.sampling_freq)
                data = loop[(n0 + np.arange(n)) % len(loop)].copy()
            else:
                data = fn(idx, n0, n, ch.sampling_freq)
            self._truth[ch.name].append(data.copy())
            if self._rng.random() < self._drop_rate:
                lo = int(self._rng.integers(0, n))
                hi = int(min(n, lo + self._rng.integers(1, max(2, n // 2 + 1))))
                data[lo:hi] = np.nan
            self._sent[ch.name] = target
            out[ch.name] = data
        return out

    def device_summary(self) -> list[str]:
        return ["Simulated EMG", "Simulated motion"]

    def stop(self) -> None:
        self._stopped = True

    def recover(self, channel: str, start: int, count: int) -> np.ndarray | None:
        if not self._stopped:
            raise RuntimeError("Recovery is only available after stopping.")
        truth = np.concatenate(self._truth[channel]) if self._truth[channel] else np.empty(0)
        return truth[start:start + count].copy()
