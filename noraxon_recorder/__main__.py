"""Entry point: ``python -m noraxon_recorder [--simulate]``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="noraxon_recorder", description=__doc__)
    parser.add_argument("--simulate", action="store_true",
                        help="use a simulated device instead of Noraxon hardware")
    parser.add_argument("--output", type=Path, help="folder for saved recordings")
    parser.add_argument("--emg-rate", type=float, help="requested EMG sampling rate in Hz")
    parser.add_argument("--motion-rate", type=float, help="requested motion sampling rate in Hz")
    parser.add_argument("--config-dir", default="", help="AcquireCom configuration directory")
    args = parser.parse_args(argv)

    from PySide6 import QtWidgets

    from .gui import MainWindow, default_output_dir

    simulate = args.simulate or sys.platform != "win32"
    if simulate:
        from .sim_backend import SimBackend

        def factory(_hwnd: int):
            return SimBackend(emg_freq=args.emg_rate or 2000.0,
                              motion_freq=args.motion_rate or 100.0)
        label = "simulated device"
    else:
        from .sdk_backend import SdkBackend

        def factory(hwnd: int):
            return SdkBackend(config_dir=args.config_dir, desired_emg_freq=args.emg_rate,
                              desired_motion_freq=args.motion_rate, parent_hwnd=hwnd)
        label = "Noraxon SDK"

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    win = MainWindow(factory, label, args.output or default_output_dir())
    if simulate and not args.simulate:
        win.log_msg("Not running on Windows, so the simulated device is used.")
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
