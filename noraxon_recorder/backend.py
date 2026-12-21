"""Common interface for acquisition backends (real Noraxon SDK or simulated)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

EMG = "emg"
MOTION = "motion"


@dataclass
class ChannelInfo:
    """Describes one acquisition channel.

    ``kind`` is EMG (1 value per sample, µV) or MOTION (3 values per sample:
    the X, Y, Z vector part of the orientation quaternion).
    """

    name: str
    kind: str
    sampling_freq: float
    units: str = ""
    device: str = ""  # logical Noraxon device(s) the channel belongs to, if known
    width: int = field(init=False)

    def __post_init__(self) -> None:
        self.width = 3 if self.kind == MOTION else 1


# Called during recovery with (channel_name, chunks_done, chunks_total).
ProgressCallback = Callable[[str, int, int], None]


class AcquisitionBackend(ABC):
    """Lifecycle: connect() -> select() -> start() -> poll()* -> stop() -> recover()*
    -> [select() ->] start() ... -> close()."""

    channels: list[ChannelInfo]

    @abstractmethod
    def connect(self, include_emg: bool = True, include_motion: bool = True) -> list[ChannelInfo]:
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
