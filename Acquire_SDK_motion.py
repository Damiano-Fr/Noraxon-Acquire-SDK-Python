# Importing necessary packages
import time
import numpy as np
from comtypes.safearray import safearray_as_ndarray
from comtypes.automation import VARIANT
import comtypes.client
import threading
import re
import pandas as pd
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
        self.start_time = None


        # Collecting information about each connected device for each type, i.e., analog, and motion
        try:
            if not self.device_manager.Setup(0):
                raise RuntimeError("Noraxon Setup cancelled")
            
            self.device = self.device_manager.GetCurrentDevice()

            # Filtering to get only .rot channels: X, Y, and Z quat components. W must be calculated later
            self.device.SetComponentFilterTags('type.input.motion.rot')
    
            segment_ID_list = []
            channel_pattern = r"line\.human\.(.*?);"
            for i in range(self.device.GetComponentCount()):
                channel_ID = self.device.GetComponent(i).QueryInterface(sdk.IMotionInput).GetId()
                segment_ID = re.findall(channel_pattern, channel_ID)[0]
                segment_ID_list.append(segment_ID)
            
            self.segment_IDs =  set(segment_ID_list) # Getting only unique segment names, no repeats
            print(f'\n{len(self.segment_IDs)} Motion sensors connected:')
            print(self.segment_IDs)
            
            if self.device.GetComponentCount() > 0:
                self.motion_channels = []
                for component_idx in range(self.device.GetComponentCount()): 
                    self.motion_channels.append(self.device.GetComponent(component_idx).QueryInterface(sdk.IMotionInput))
                    self.motion_channels[component_idx].Enable()
                    self.motion_channels[component_idx].RecoveryEnable()
                    self.motion_channels[component_idx].SetDesiredFrequency(50) 
            else:
                self.motion_channels = None
            
            self.device.Activate()
            self.session_id = self.device.GetSession()

            self.sampling_freq = self.motion_channels[0].GetFrequency()
            print(f'\nSampling frequency: {self.sampling_freq} Hz\n')

            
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
        self.device.Deactivate()
        print("\nStreaming stopped.\n")
        

        # Creating an empty dictionary to hold the location and values of recovered data chunks
        self.recovered_chunks = {}

        # Iterating through all channels to retrieve missing data
        for motion_channel in self.motion_channels:
            channel_pattern = r"line\.human\.(.*?);"
            channel_ID = motion_channel.GetId()
            segment_ID = re.findall(channel_pattern, channel_ID)[0]

            self.recovered_chunks[segment_ID] = []

            X_vals = np.array(X[segment_ID])[:, None]
            Y_vals = np.array(Y[segment_ID])[:, None]
            Z_vals = np.array(Z[segment_ID])[:, None]
            XYZ = np.hstack((X_vals, Y_vals, Z_vals))
        
            # For motion, missing data will result in X=Y=Z=nan
            nan_mask = np.isnan(XYZ[:,0])

            if nan_mask.any():
                nan_indices = np.where(nan_mask)[0]
                loss_percent = len(nan_indices) / len(X_vals) * 100
            
                print(f'\n{loss_percent:.3f}% data loss for {segment_ID}.')
                motion_channel.RecoveryStart(self.session_id)
                
                # Identifying indices and lengths of missing value chunks
                missing_chunks = find_missing_chunks(nan_indices)
                
                # Looping through each chunk and appending it's info to self.recovered_chunks[segment_ID]
                #for chunk in missing_chunks:
                for chunk in tqdm(missing_chunks, desc=f"Recovering data for {segment_ID}"):
                    # extracting the start idx and length of the current chunk
                    chunk_start = chunk[0]
                    chunk_length = chunk[1]
                    
                    # Creating a buffer to hold the chunk's values
                    try:
                        recovery_buffer = VARIANT(np.zeros((3, chunk_length), dtype=np.float64)) 
                        # Change the size of the recovery buffer to be like 50 rows and 100 columns to see if making it bigger helps?
                        # Asking the sensor for the chunk and retreiving it
                        motion_channel.RecoveryBlockAsk(chunk_start, chunk_length)
                        motion_channel.RecoveryBlockGet(recovery_buffer,0)
                        self.recovered_chunks[segment_ID].append((chunk_start, np.array(list(recovery_buffer))[0]))
                    except Exception:
                        error_text = self.device_manager.GetLastErrorText()
                        # If SDK error message exists, print it to the console
                        if error_text:
                            raise RuntimeError(f'{error_text}')
                        else:
                            raise RuntimeError
                        
                    # Storing the starting index and the values of the chunk
                    #self.recovered_chunks[segment_ID].append((chunk_start, np.array(list(recovery_buffer))[0]))
                
                print(f'Data recovery complete for {segment_ID}.')
                
            else:
                # No data was lost, so we know that the loss% is 0
                print(f'\n0.000% data loss for {segment_ID}.')
                       
        for channel_idx in range(len(self.motion_channels)):
            self.motion_channels[channel_idx] = None
             
        self.device_manager = self.device = None

    def transfer(self):
        """ perform data transfer and parsing operation """
        channel_pattern = r"line\.human\.(.*?);"
        buffer_X, buffer_Y, buffer_Z = {}, {}, {}
        try:
            state = self.device.Transfer()
            if state & sdk.TransferDataReady:
                with safearray_as_ndarray:
                    if self.motion_channels is not None:
                        for motion_channel in self.motion_channels:
                            count = motion_channel.GetQuantCount()
                            if count > 0:
                                # Creating the buffer
                                buffer = VARIANT(np.zeros((3, count), dtype=np.float64))
                                motion_channel.GetQuants(0, count, buffer, 0)
                                # Simplifying buffer keys so that they match the segment_ID, e.g., 'spine.upper'
                                buffer_X[re.findall(channel_pattern,motion_channel.GetId())[0]] = list(buffer.value[0])
                                buffer_Y[re.findall(channel_pattern,motion_channel.GetId())[0]] = list(buffer.value[1])
                                buffer_Z[re.findall(channel_pattern,motion_channel.GetId())[0]] = list(buffer.value[2])              
                     
        except Exception:
            error_text = self.device_manager.GetLastErrorText()
            # If SDK error message exists, print it to the console
            if error_text:
                raise RuntimeError(f'{error_text}')
            else:
                raise RuntimeError
            
        return buffer_X, buffer_Y, buffer_Z

def wait_for_enter(stop_event):
    """Wait for user to press Enter to stop transfer."""
    input("\nPress ENTER again to stop streaming...\n")
    stop_event.set()

def find_missing_chunks(loss_indices):
    """
    Takes loss_indices and returns a list of 1D numpy arrays
    [start_index, length] for each contiguous missing chunk.
    """
    idx = np.asarray(loss_indices)

    # No missing indices
    if idx.size == 0:
        return []

    missing_chunks = []

    # Initialize first chunk
    start = idx[0]
    prev = idx[0]
    length = 1

    # Iterate over remaining indices and group contiguous ones
    for i in idx[1:]:
        if i == prev + 1:
            # Still in the same contiguous chunk
            length += 1
        else:
            # End of current chunk, save it
            missing_chunks.append([start, length])
            # Start a new chunk
            start = i
            length = 1
        prev = i

    # Append the final chunk
    missing_chunks.append([start, length])

    return missing_chunks


if __name__ == "__main__":
    np.set_printoptions(edgeitems=10, linewidth=250, precision=5)

    X, Y, Z = {}, {}, {}
    # Main data loop
    with Reader() as reader: # Open hardware setup dialogue
        
        # Setting up the dictionaries to hold transferred data before recording starts
        buffer_X = None
        
        # If X_buffer is still None, keep trying until it isn't
        while not buffer_X:
            buffer_X, buffer_Y, buffer_Z = reader.transfer()
 
        # Inititializing dicts to hold buffer values for each sensor for each axis
        segment_IDs =  reader.segment_IDs
        for segment_ID in segment_IDs:
            X[f'{segment_ID}'] = []
            Y[f'{segment_ID}'] = []
            Z[f'{segment_ID}'] = []
        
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
            buffer_X, buffer_Y, buffer_Z = reader.transfer()
            elapsed = time.time() - start_time
            sys.stdout.write(f"\rRecording duration: {elapsed:0.2f} sec")
            sys.stdout.flush()
            # If buffer is empty, wait 0.1 seconds and try again
            if not buffer_X:
                elapsed = time.time() - start_time
                sys.stdout.write(f"\rRecording duration: {elapsed:0.2f} sec")
                s = 0.1
                time.sleep(s)
            else:
                # Add current buffer data to running list
                for X_channels, Y_channels, Z_channels in zip(buffer_X.items(), buffer_Y.items(), buffer_Z.items()):
                    X[f'{X_channels[0]}'].extend(X_channels[1])
                    Y[f'{Y_channels[0]}'].extend(Y_channels[1])
                    Z[f'{Z_channels[0]}'].extend(Z_channels[1])
                    
    sampling_freq = reader.sampling_freq
    
    # Converting to dataframes
    X_df = pd.DataFrame(X)
    Y_df = pd.DataFrame(Y)
    Z_df = pd.DataFrame(Z)

    # Finding common channels among all 3 axes
    common_channels = X_df.columns.intersection(Y_df.columns).intersection(Z_df.columns)
    
    quaternion_df = pd.DataFrame()
    
    for channel_name in common_channels:
        # Append compoenents of channels to quaternion_df and rename accordingly
        quaternion_df[f'{channel_name}-X'] = X_df[channel_name]
        quaternion_df[f'{channel_name}-Y'] = Y_df[channel_name]
        quaternion_df[f'{channel_name}-Z'] = Z_df[channel_name]
        quaternion_df[f'{channel_name}-W'] = np.nan
        
    prerecovery_df = quaternion_df.copy()  
    
    # Retreiving recovered chunks
    recovered_chunks = reader.recovered_chunks
    
    for channel_name in common_channels:
        # Inserting recovered data into quaternion_df
        for chunk in recovered_chunks[channel_name]:
            chunk_start_idx = chunk[0]
            chunk_values = chunk[1]
            
            chunk_df = pd.DataFrame(chunk_values.T, 
                            columns=[f'{channel_name}-X',
                                     f'{channel_name}-Y',
                                     f'{channel_name}-Z'])
            
            quaternion_df.loc[
                       chunk_start_idx : chunk_start_idx + chunk_df.shape[0] - 1,
                       [f'{channel_name}-X',
                        f'{channel_name}-Y',
                        f'{channel_name}-Z']
                   ] = chunk_df.values
        
        quaternion_df[f'{channel_name}-W'] = np.sqrt(np.clip(1 - (quaternion_df[f'{channel_name}-X']**2 + quaternion_df[f'{channel_name}-Y']**2 + quaternion_df[f'{channel_name}-Z']**2), 0, None))    
        
    
    # Adding time column
    quaternion_df.insert(0,'time', quaternion_df.index/sampling_freq)
    
    # Exporting as CSV
    file_name = r'..\Motion_data.csv'
    quaternion_df.to_csv(file_name)
    print(f'\nData succesfully saved and exported to {file_name}')
    

