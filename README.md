# Noraxon Acquire SDK – Python Examples

## Overview
This repository contains two Python examples demonstrating how to use the **Noraxon Acquire SDK** for device communication, data streaming, and biomechanical signal acquisition.  
The examples show how to initialize Noraxon devices, stream data in real time through the COM interface, and parse and save the resulting data to .csv files for further signal processing and analysis.

| Example File | Description |
|---------------|-------------|
| **Acquire_SDK_EMG.py** | Streams raw EMG signals in microvolts (µV) from connected Noraxon EMG sensors, and saves the recordings as a .csv file. |
| **Acquire_SDK_Motion.py** | Streams quaternion data from Noraxon MyoMotion sensors, representing 3D orientation of each segment. The W component is calculated from the measured X, Y, and Z components. Recordings are saved to a .csv file. |

Both examples use the same `Reader` class structure for connecting to devices, transferring data buffers, and managing SDK state safely within a Python context.

## Noraxon Recorder (desktop app)

`noraxon_recorder/` is a desktop app built on the same SDK. It records EMG and MyoMotion together, with live plots, automatic recovery of lost samples, and CSV export.

![Noraxon Recorder](docs/recorder.png)

### Install and run (Windows)
```bash
pip install -r requirements.txt
python -m noraxon_recorder
```
1. Tick **EMG**, **Motion** or both, then press **Connect…**. The Noraxon hardware setup dialog opens so you can choose the devices.
   The **Channels** tab then lists the channels of your sensors, grouped by serial number, with each sensor's IMU lines typed as Acc, Gyro or Mag. Channels not tied to a sensor (e.g. `line.1`) are hidden unless you tick **Show channels without a sensor**. Names come from the labels in Noraxon's hardware setup, so renaming a sensor there shows up on the next Connect; double-click a name to type your own (clear it to go back). IMU lines are named after their sensor, e.g. `Biceps Acc X`. **My sensors only** ticks just the EMG of your sensors. Ticks and names are remembered, and names are used in the plots, the CSV column headers and the info file. Only ticked channels are activated and recorded.
2. Optionally type a recording **Name** and choose the output **Folder** (default `Documents\Noraxon Recordings`).
3. Press **Start**. While recording, type an optional text and press **Add marker** (or Enter, or Ctrl+M) to mark the moment; a dashed line appears on every plot. Each plot tab has a **Dynamic Y axis** switch: on, every plot rescales to its own signal; off, the **Fixed range** (e.g. ± 500 µV) applies to all plots in the tab. The choice is remembered.
   The EMG tab shows raw µV per channel. The Motion tab shows the X, Y, Z, W quaternion per segment.
4. Press **Stop and save**. Any samples lost over the wireless link are fetched back from the sensors, and the app then writes:
   - `<name>_emg.csv`: `time` plus one column per EMG channel (µV)
   - `<name>_imu.csv`: `time` plus one column per ticked IMU line (Acc / Gyro / Mag)
   - `<name>_motion.csv`: `time` plus `<segment>-X/Y/Z/W` for each segment
   - `<name>_markers.csv` (when you placed markers): `time` (s from the start, same scale as the data files), `clock` (computer time) and `text`
   - `<name>_info.json`: sampling rates, sample counts and data loss before and after recovery
   - If channels of one type run at different sampling rates (for example two sensor generations in one profile), each rate gets its own file, such as `<name>_emg_2000Hz.csv` and `<name>_emg_1000Hz.csv`, so every file has a correct time column.
5. Press **Start** again for another recording. You don't need to reconnect.

After each recording the app checks for two problems and warns in the log:
- **Replayed data**: a channel that repeats exactly on a loop comes from a demo or playback source, not a live sensor. It is unticked automatically.
- **Sample rate mismatch**: a channel that delivers a different number of samples per second than it reports (for example, an Ultium set to 4000 Hz while the EMG IMU limits it to 2000 Hz) would get a wrong time axis.

Options: `--output <folder>`, `--emg-rate <Hz>`, `--motion-rate <Hz>` (requested rates; the hardware may grant a different rate, and the app shows the actual one), `--config-dir <dir>`.

### Try it without hardware
`python -m noraxon_recorder --simulate` uses a simulated device with 4 EMG channels at 2000 Hz and 3 motion segments at 100 Hz. It drops random blocks of samples so that recovery gets exercised. The simulator is used automatically on platforms other than Windows.

### Tests
```bash
pip install -r requirements-dev.txt
python -m pytest
```

### Layout
| File | Purpose |
|---|---|
| `noraxon_recorder/sdk_backend.py` | Real hardware through Easy2.AcquireCom (Windows, `comtypes`) |
| `noraxon_recorder/sim_backend.py` | Simulated device |
| `noraxon_recorder/recording.py` | Sample storage, gap recovery, quaternion W, CSV/JSON export |
| `noraxon_recorder/gui.py` | PySide6 + pyqtgraph user interface |

### Note on quaternion W
The SDK streams only the vector part (X, Y, Z) of each orientation quaternion. W is computed as `sqrt(1 − (X² + Y² + Z²))`, taking W ≥ 0. The original `Acquire_SDK_motion.py` used `1 − sqrt(X² + Y² + Z²)`, which does not give a unit quaternion. That example has been corrected too.

## Requirements
- **Operating System:** Windows 10 or later  
- **Python Version:** 3.10 or later  
- **Noraxon AcquireCom SDK:** Installed and registered on your system  
- **Microsoft Visual C++ Redistributable:** Required for COM support  

### Python Dependencies
Both scripts use the following packages:

```bash
pip install numpy pandas matplotlib comtypes threading time re sys tqdm
```

## Usage
### Acquire_SDK_EMG.py
1. Run the script. The Noraxon hardware setup dialog should open allowing the user to select devices.
2. Select desired EMG devices.
3. When prompted, press **ENTER** to begin streaming.
4. Press **ENTER** again to stop streaming.
5. Wait for data recovery to complete if necessary.
6. Signals are plotted and exported to a .csv file.

### Acquire_SDK_Motion.py
1. Run the script. The Noraxon hardware setup dialog should open allowing the user to select devices.
2. Select desired Motion devices.
3. When prompted, press **ENTER** to begin streaming.
4. Press **ENTER** again to stop streaming.
5. Wait for data recovery to complete if necessary.
6. The 'W' quaternion components are calculated from the X, Y, and Z components streamed from the sensors.
7. Quaternion values (X,Y,Z,W) are exported as a .csv file.


## Troubleshooting
If you encounter CoInitialize or COMObject errors, ensure all instances of Noraxon Acquire are closed before running the script.
Restart your Python environment and reinitialize the SDK if necessary. For errors related to sensor activation, check that connections between your computer, the reciever, and charging cradle are secure. If activation errors persist, turn all sensors off and back on. 


## License
© 2025 Noraxon USA

For educational and demonstration purposes only. Redistribution of Noraxon SDK binaries or proprietary components is prohibited.






