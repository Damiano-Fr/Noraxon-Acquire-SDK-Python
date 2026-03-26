# Importing necessary packages
import time
import numpy as np
import pandas as pd
from comtypes.safearray import safearray_as_ndarray
from comtypes.automation import VARIANT
import comtypes.client
import threading
import matplotlib.pyplot as plt
import sys
from tqdm import tqdm

try:
    import comtypes.gen.Easy2AcquireCom as sdk
except ImportError:
    comtypes.client.GetModule(
        ('{089FD02C-0456-4A18-BB0A-C34D001D93BD}', 1, 0) # Easy2AcquireCom Type Library (1.0)
    )
    import comtypes.gen.Easy2AcquireCom as sdk

class Reader():
    """ class for accessing devices from AcquireCom SDK  """

    def __enter__(self):
        """ connect to the device at context initialization """
        self.device_manager = comtypes.client.CreateObject(sdk.DeviceManager._reg_clsid_)
        self.device_manager.Initialize('')
        self.device_manager.ClearLastErrorText()


        # Collecting information about each connected device with type: 'type.input.analog.emg'
        try:
            if not self.device_manager.Setup(0):
                raise RuntimeError("Noraxon Setup cancelled")
            
            self.device = self.device_manager.GetCurrentDevice()
            
            # Filtering to retreive only EMG channels
            self.device.SetComponentFilterTags('type.input.analog.emg')
            if self.device.GetComponentCount() > 0:
                print(f'\n{self.device.GetComponentCount()} EMG sensors connected:')
                
                # Creating empty lists to hold channel IDs and variables
                self.EMG_ID_list = []
                self.EMG_channels = []
                
                #self.device.Activate()
                
                for component_idx in range(self.device.GetComponentCount()):
                    EMG_channel_ID = self.device.GetComponent(component_idx).QueryInterface(sdk.IAnalogInput).GetId()
                    EMG_channel_tag = self.device.GetComponent(component_idx).QueryInterface(sdk.IAnalogInput).GetTags()
                    self.EMG_ID_list.append(EMG_channel_ID)
                    
                    print(EMG_channel_tag[0])

                   
                    self.EMG_channels.append(self.device.GetComponent(component_idx).QueryInterface(sdk.IAnalogInput))
                    self.EMG_channels[component_idx].Enable()
                    self.EMG_channels[component_idx].RecoveryEnable()
                    self.EMG_channels[component_idx].SetDesiredFrequency(2000) # This does not seem to be working


            else:
                self.EMG_channels = None
            
            self.device.Activate()
            self.session_id = self.device.GetSession()
            #print(f'Session ID: {self.session_id}')
            self.sampling_freq = self.EMG_channels[0].GetFrequency()
            print(f'\nSampling frequency: {self.sampling_freq} Hz\n')
            # print(".SetDesiredFrequency() does not seem to change the actual sampling frequency")
            
            
        except Exception:
            error_text = self.device_manager.GetLastErrorText()
            # If SDK error message exists, print it to the console
            if error_text:
                raise RuntimeError(f'{error_text}')
            else:
                raise RuntimeError

        return self

    def __exit__(self, *args, **kwargs):
        """ release devices when leaving the context """
        self.device.Stop()
        print("\nStreaming stopped.\n")
        # we may optionally read buffered data after stop until device.Transfer() & sdk.TransferMoreExpected is zero
        self.device.Deactivate()
        
        # Creating an empty dictionary to hold the location and values of recovered data chunks
        self.recovered_chunks = {}

        for EMG_channel in self.EMG_channels:
            self.recovered_chunks[EMG_channel.GetTags()[0]] = []

            channel_vals = np.array(EMG_signal[EMG_channel.GetTags()[0]])
            # Data recovery sequence
            nan_mask = np.isnan(channel_vals)
            if nan_mask.any():
                nan_indices = np.where(nan_mask)[0]
                loss_percent = len(nan_indices) / len(channel_vals) * 100
                
                print(f'\n{loss_percent:.3f}% data loss for {EMG_channel.GetTags()[0]}.')
                EMG_channel.RecoveryStart(self.session_id)
                
                # Identifying indices and lengths of missing value chunks
                nan_chunks = find_nan_chunks(nan_mask)
                
                # Looping through each chunk and appending it's info to self.recovered_chunks[EMG_TAG]
                #for chunk in nan_chunks:
                for chunk in tqdm(nan_chunks, desc=f"Recovering data for {EMG_channel.GetTags()[0]}"):
                    
                    # extracting the start idx and length of the current chunk
                    chunk_start = chunk[0]
                    chunk_length = chunk[1]
                    
                    # Creating a buffer to hold the chunk's values
                    recovery_buffer = VARIANT(np.zeros(chunk_length, dtype=np.float64))
                    try:
                        # Asking the sensor for the chunk and retreiving it
                        EMG_channel.RecoveryBlockAsk(chunk_start, chunk_length)
                        EMG_channel.RecoveryBlockGet(recovery_buffer,0)
                    
                    except Exception:
                        error_text = self.device_manager.GetLastErrorText()
                        # If SDK error message exists, print it to the console
                        if error_text:
                            raise RuntimeError(f'{error_text}')
                        else:
                            raise RuntimeError
                
                    # Storing the starting index and the values of the chunk
                    self.recovered_chunks[EMG_channel.GetTags()[0]].append((chunk_start, np.array(list(recovery_buffer)).flatten()))
                
                print(f'Data recovery complete for {EMG_channel.GetTags()[0]}.')
            
            else:
                # No data was lost, so we know that the % is 0
                print(f'\n0.000% data loss for {EMG_channel.GetTags()[0]}.')
            
        for channel_idx in range(len(self.EMG_channels)):
            self.EMG_channels[channel_idx] = None
            
        self.device_manager = self.device = None

    def transfer(self):
        """ perform data transfer and parsing operation """
        EMG_buffer = {}
        try:
            state = self.device.Transfer()
            if state & sdk.TransferDataReady:
                with safearray_as_ndarray:
                    if self.EMG_channels is not None:
                        for EMG_channel in self.EMG_channels:
                            count = EMG_channel.GetQuantCount()
                            if count > 0:
                                buffer = VARIANT(np.zeros(count, dtype=np.float64)) 
                                EMG_channel.GetQuants(0, count, buffer, 0)
                                
                                EMG_buffer[str(EMG_channel.GetTags()[0])] = list(buffer)
     

        except Exception:
             error_text = self.device_manager.GetLastErrorText()
             # If SDK error message exists, print it to the console
             if error_text:
                 raise RuntimeError(f'{error_text}')
             else:
                 raise RuntimeError
                 
        return EMG_buffer

def wait_for_enter(stop_event):
    """Wait for user to press Enter to stop transfer."""
    input("\nPress ENTER again to stop streaming...\n")
    stop_event.set()



def find_nan_chunks(nan_mask):
    nan_chunks = []
    start_idx = -1
    length = 0
    
    for i, val in enumerate(nan_mask):

        if val:  # True = NaN
            if start_idx == -1:  # start of new chunk
                start_idx = i
            length += 1

        else:  # False = not NaN
            if start_idx != -1:
                nan_chunks.append((start_idx, length))
                # reset
                start_idx = -1
                length = 0

    # If array ends while inside a chunk
    if start_idx != -1:
        nan_chunks.append((start_idx, length))

    return nan_chunks

    

if __name__ == "__main__":
    np.set_printoptions(edgeitems=10, linewidth=250, precision=5)

    EMG_signal = {}
    # Main data loop
    with Reader() as reader: # Open hardware setup dialogue
        
        # Prompt the user to begin data transfer
        input("\nPress ENTER to start streaming...\n")
        start_time = time.time()
        
        # Create the event
        stop_event = threading.Event()
        
        # Start a background thread that waits for Enter to stop
        stop_thread = threading.Thread(target=wait_for_enter, args=(stop_event,))
        stop_thread.start()

        #while not stop_flag:
        while not stop_event.is_set():
            EMG_buffer = reader.transfer()
            elapsed = time.time() - start_time
            sys.stdout.write(f"\rRecording duration: {elapsed:0.2f} sec")
            sys.stdout.flush()
            if not EMG_buffer:
                s = 0.1
                #print(f'\n Buffer empty, waiting {s} second(s)\n')
                time.sleep(s)
            else:
                # Adding buffer values to running EMG_signal list for each sensor
                for channel_tag, signal in EMG_buffer.items():
                    if not f"{channel_tag}" in EMG_signal:
                        EMG_signal[f'{channel_tag}'] = []
                    EMG_signal[f'{channel_tag}'].extend(signal[0])
        
    sampling_freq = reader.sampling_freq

    # Converting to dataframe
    EMG_df = pd.DataFrame(EMG_signal)
    
    prerecovery_df = EMG_df.copy()
    
    # Retreiving recovered chunks
    recovered_chunks = reader.recovered_chunks
    
    # Replacing missing values with recovered chunks
    for sensor_label in EMG_df.columns:
        for chunk in recovered_chunks[sensor_label]:
            chunk_start_idx = chunk[0]
            chunk_values = chunk[1]
            EMG_df.loc[chunk_start_idx : chunk_start_idx + len(chunk_values) - 1, sensor_label] = chunk_values
    
    # Adding time column
    EMG_df.insert(0,'time', EMG_df.index/sampling_freq)
    
    # Exporting as CSV
    file_name = r'..\EMG_data.csv'
    EMG_df.to_csv(file_name)
    print(f'\nData succesfully saved and exported to {file_name}')
    
    # Plotting available channels
    for channel in EMG_df.columns:
        plt.plot(EMG_df.index, EMG_df[channel])
        plt.title(f'{channel}')
        plt.ylabel('μV')
        plt.xlabel('Sample')
        plt.show()    