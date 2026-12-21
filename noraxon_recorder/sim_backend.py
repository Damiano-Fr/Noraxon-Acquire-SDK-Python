"""Simulated Noraxon device for developing and demoing the app without hardware."""

from __future__ import annotations

import time
from typing import Callable

import numpy as np

from .backend import ANALOG, EMG, MOTION, AcquisitionBackend, ChannelInfo

# Mirrors a typical Ultium profile: EMG sensors named after their serial number,
# each with an IMU accelerometer, plus a motion system without serials.
DEFAULT_SERIALS = ["240ec", "240ed", "240eb", "240ea"]
DEFAULT_SEGMENTS = ["pelvis", "thigh.left", "shank.left"]


class SimBackend(AcquisitionBackend):
    """Generates EMG bursts and slowly rotating segment orientations.

    ``drop_rate`` is the chance, per poll, that a block of samples on one
    channel arrives as NaN (as with wireless packet loss). The true values stay
    available through recover(), like the sensors' on-board memory.
    """

    def __init__(self, serials: list[str] | None = None, segments: list[str] | None = None,
                 emg_freq: float = 2000.0, motion_freq: float = 100.0, analog_freq: float = 200.0,
                 accel: bool = True, drop_rate: float = 0.03,
                 sensor_names: dict[str, str] | None = None, unassigned: int = 2,
                 seed: int | None = None, clock: Callable[[], float] = time.monotonic,
                 looped: dict[str, float] | None = None) -> None:
        self._serials = DEFAULT_SERIALS if serials is None else serials
        self._segments = DEFAULT_SEGMENTS if segments is None else segments
        self._accel = accel
        self._sensor_names = sensor_names or {}  # serial -> label from the hardware setup
        self._unassigned = unassigned  # generic channels not tied to a sensor, like "line.1"
        self._freq = {EMG: emg_freq, MOTION: motion_freq, ANALOG: analog_freq}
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

    def connect(self, include_emg: bool = True, include_motion: bool = True,
                include_analog: bool = True) -> list[ChannelInfo]:
        self.channels = []
        dev = "Simulated Ultium [device.ultium]"
        for serial in self._serials:
            src = f"emg.{serial};line.noraxon_g3_{serial};device.ultium"
            if include_emg:
                self.channels.append(ChannelInfo(f"line.noraxon_g3_{serial}", EMG, self._freq[EMG],
                                                 "µV", device=dev, source_id=src,
                                                 default_label=self._sensor_names.get(serial, "")))
            if include_analog and self._accel:
                for prefix, units in (("a", "mG"), ("g", "deg/s"), ("m", "mGauss")):
                    for axis in "xyz":
                        self.channels.append(ChannelInfo(
                            f"line.noraxon_g3_{serial}.{prefix}{axis}", ANALOG, self._freq[ANALOG],
                            units, device=dev, source_id=f"imu.{serial}.{prefix}{axis};device.ultium"))
        for i in range(1, self._unassigned + 1):
            if include_emg:
                self.channels.append(ChannelInfo(f"line.{i}", EMG, 1000.0, "µV",
                                                 device="Simulated demo [device.demo]",
                                                 source_id=f"line.{i};device.demo"))
        if include_motion:
            self.channels += [ChannelInfo(s, MOTION, self._freq[MOTION], "quaternion",
                                          device="Simulated MyoMotion [device.myomotion]",
                                          source_id=f"line.human.{s};device.myomotion")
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

    def _acc(self, idx: int, n0: int, n: int, fs: float) -> np.ndarray:
        t = (n0 + np.arange(n)) / fs
        g = 1.0 if idx % 3 == 2 else 0.0  # gravity on the z axis
        return g + 0.3 * np.sin(2 * np.pi * 0.5 * t + idx) + 0.02 * self._rng.standard_normal(n)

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
        counters = {EMG: 0, MOTION: 0, ANALOG: 0}
        for ch in self.channels:
            idx = counters[ch.kind]
            counters[ch.kind] += 1
            target = int(elapsed * ch.sampling_freq + 1e-6)
            n0 = self._sent[ch.name]
            n = target - n0
            if n <= 0:
                continue
            fn = {EMG: self._emg, MOTION: self._quat, ANALOG: self._acc}[ch.kind]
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
        return ["Simulated Ultium [device.ultium]", "Simulated MyoMotion [device.myomotion]"]

    def stop(self) -> None:
        self._stopped = True

    def recover(self, channel: str, start: int, count: int) -> np.ndarray | None:
        if not self._stopped:
            raise RuntimeError("Recovery is only available after stopping.")
        truth = np.concatenate(self._truth[channel]) if self._truth[channel] else np.empty(0)
        return truth[start:start + count].copy()
