"""Common interface for acquisition backends (real Noraxon SDK or simulated)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import re
from typing import Callable

import numpy as np

EMG = "emg"
MOTION = "motion"
ANALOG = "analog"  # other 1D analog inputs, e.g. the IMU accelerometer of an EMG sensor
KIND_LABELS = {EMG: "EMG", ANALOG: "IMU", MOTION: "Motion"}

# Ultium EMG sensors expose their IMU as analog lines named <emg line>.<a|g|m><x|y|z>.
_IMU_SUFFIX = re.compile(r"\.(a|acc|accel|g|gyr|gyro|m|mag)[._]?([xyz])$", re.I)
_IMU_TYPES = {"a": "Acc", "acc": "Acc", "accel": "Acc", "g": "Gyro", "gyr": "Gyro", "gyro": "Gyro",
              "m": "Mag", "mag": "Mag"}
_UNIT_TYPES = {"mg": "Acc", "g": "Acc", "m/s2": "Acc", "deg/s": "Gyro", "dps": "Gyro",
               "°/s": "Gyro", "rad/s": "Gyro", "ut": "Mag", "mgauss": "Mag", "gauss": "Mag"}


def imu_parts(name: str, units: str = "") -> tuple[str, str] | None:
    """('Acc' | 'Gyro' | 'Mag', 'X' | 'Y' | 'Z') for an IMU analog line, else None."""
    m = _IMU_SUFFIX.search(name)
    if m:
        return _IMU_TYPES[m.group(1).lower()], m.group(2).upper()
    unit_type = _UNIT_TYPES.get(units.strip().lower())
    if unit_type:
        axis = name[-1].upper() if name[-1:].lower() in "xyz" else ""
        return unit_type, axis
    return None


@dataclass
class ChannelInfo:
    """Describes one acquisition channel.

    ``kind`` is EMG (1 value per sample, µV), ANALOG (1 value per sample, other
    units) or MOTION (3 values per sample: the X, Y, Z vector part of the
    orientation quaternion). ``name`` is the SDK's identifier and never changes;
    ``label`` is the user's own name for it (e.g. the muscle or body part).
    """

    name: str
    kind: str
    sampling_freq: float
    units: str = ""
    device: str = ""  # logical Noraxon device(s) the channel belongs to, if known
    source_id: str = ""  # SDK id and tags, used to match channels to sensor serials
    label: str = ""  # the user's own name, typed in the app
    default_label: str = ""  # name from the Noraxon hardware setup, if any
    width: int = field(init=False)

    def __post_init__(self) -> None:
        self.width = 3 if self.kind == MOTION else 1

    @property
    def display(self) -> str:
        return self.label.strip() or self.default_label.strip() or self.name

    @property
    def type_label(self) -> str:
        """'EMG', 'Motion', or for IMU lines 'Acc' / 'Gyro' / 'Mag'."""
        if self.kind == ANALOG:
            parts = imu_parts(self.name, self.units)
            if parts:
                return parts[0]
        return KIND_LABELS.get(self.kind, self.kind)


# Called during recovery with (channel_name, chunks_done, chunks_total).
ProgressCallback = Callable[[str, int, int], None]


class AcquisitionBackend(ABC):
    """Lifecycle: connect() -> select() -> start() -> poll()* -> stop() -> recover()*
    -> [select() ->] start() ... -> close()."""

    channels: list[ChannelInfo]

    @abstractmethod
    def connect(self, include_emg: bool = True, include_motion: bool = True,
                include_analog: bool = True) -> list[ChannelInfo]:
        """Choose the hardware profile and list its channels.

        Returns every available channel; nothing streams until select().
        Raises RuntimeError on failure or if the user cancels the hardware setup.
        """

    @abstractmethod
    def select(self, names: list[str]) -> list[ChannelInfo]:
        """Enable only the named channels and activate the device.

        Returns the selected channels with the sampling rates the hardware granted.
        """

    @abstractmethod
    def start(self) -> None:
        """Begin delivering samples through poll()."""

    @abstractmethod
    def poll(self) -> dict[str, np.ndarray]:
        """Return newly arrived samples per channel.

        EMG arrays have shape (n,), motion arrays (n, 3). Samples lost over the
        wireless link are NaN.
        """

    @abstractmethod
    def stop(self) -> None:
        """Stop and deactivate the device."""

    @abstractmethod
    def recover(self, channel: str, start: int, count: int) -> np.ndarray | None:
        """Fetch ``count`` samples starting at ``start`` from the sensor's memory.

        Only valid after stop(). Returns None if recovery is unsupported.
        """

    def device_summary(self) -> list[str]:
        """Human-readable list of the devices in the hardware profile, if known."""
        return []

    def close(self) -> None:
        """Release resources. Safe to call more than once."""
