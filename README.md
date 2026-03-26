# Noraxon Acquire SDK – Python Examples

## Overview
This repository contains two Python examples demonstrating how to use the **Noraxon Acquire SDK** for device communication, data streaming, and biomechanical signal acquisition.  
The examples show how to initialize Noraxon devices, stream data in real time through the COM interface, and parse and save the resulting data to .csv files for further signal processing and analysis.

| Example File | Description |
|---------------|-------------|
| **Acquire_SDK_EMG.py** | Streams raw EMG signals in microvolts (µV) from connected Noraxon EMG sensors, and saves the recordings as a .csv file. |
| **Acquire_SDK_Motion.py** | Streams quaternion data from Noraxon MyoMotion sensors, representing 3D orientation of each segment. The W component is calculated from the measured X, Y, and Z components. Recordings are saved to a .csv file. |

Both examples use the same `Reader` class structure for connecting to devices, transferring data buffers, and managing SDK state safely within a Python context.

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






