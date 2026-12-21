"""Backend that talks to Noraxon hardware through the Easy2.AcquireCom COM SDK.

Windows only. Follows the operating cycle in the AcquireCom documentation and the
calling conventions of the official examples (Acquire_SDK_EMG.py and
Acquire_SDK_motion.py). All calls must happen on the thread that created the
backend, because the COM objects live in that thread's apartment.
"""

from __future__ import annotations

import re

import numpy as np

from .backend import ANALOG, EMG, MOTION, AcquisitionBackend, ChannelInfo

ANALOG_FILTER = "type.input.analog"
EMG_TAG = "type.input.analog.emg"
MOTION_FILTER = "type.input.motion.rot"
TRANSFER_DATA_READY = 1  # Easy2AcquireCom.TransferDataReady
_SEGMENT_PATTERN = re.compile(r"line\.human\.(.*?);")


def _load_sdk():
    try:
        import comtypes.client
    except ImportError as exc:  # pragma: no cover - depends on platform
        raise RuntimeError(
            "comtypes is not installed. The Noraxon SDK only works on Windows; "
            "use --simulate to try the app without hardware."
        ) from exc
    try:
        import comtypes.gen.Easy2AcquireCom as sdk
    except ImportError:
        try:
            comtypes.client.GetModule(
                ("{089FD02C-0456-4A18-BB0A-C34D001D93BD}", 1, 0)  # Easy2AcquireCom 1.0
            )
        except OSError as exc:
            raise RuntimeError(
                "Easy2.AcquireCom is not registered. Install the Noraxon AcquireCom SDK."
            ) from exc
        import comtypes.gen.Easy2AcquireCom as sdk
    return sdk


class SdkBackend(AcquisitionBackend):
    def __init__(self, config_dir: str = "", desired_emg_freq: float | None = None,
                 desired_motion_freq: float | None = None, parent_hwnd: int = 0) -> None:
        self._config_dir = config_dir
        self._desired = {EMG: desired_emg_freq, MOTION: desired_motion_freq}
        self._parent_hwnd = parent_hwnd
        self._manager = None
        self._device = None
        self._components: dict[str, object] = {}
        self._recovery_started: set[str] = set()
        self._device_names: dict[str, str] = {}
        self._source_ids: dict[str, str] = {}
        self._default_labels: dict[str, str] = {}
        self._enabled: set[str] = set()
        self._selected: list[str] = []
        self._session: str | None = None
        self._active = False
        self.channels: list[ChannelInfo] = []

    # -- helpers ---------------------------------------------------------
    def _error(self, fallback: str) -> RuntimeError:
        text = ""
        if self._manager is not None:
            try:
                text = self._manager.GetLastErrorText()
            except Exception:
                pass
        return RuntimeError(text or fallback)

    def _unique(self, name: str) -> str:
        base, i = name, 2
        while name in self._components:
            name = f"{base}#{i}"
            i += 1
        return name

    @staticmethod
    def _tags(comp) -> list[str]:
        try:
            tags = comp.GetTags()
        except Exception:
            return []
        if isinstance(tags, str):
            tags = tags.split(";")
        return [str(t) for t in tags if str(t)]

    def _add_components(self, kind: str, include_emg: bool, include_analog: bool) -> None:
        sdk = self._sdk
        iface = sdk.IMotionInput if kind == MOTION else sdk.IAnalogInput
        self._device.SetComponentFilterTags(MOTION_FILTER if kind == MOTION else ANALOG_FILTER)
        for idx in range(self._device.GetComponentCount()):
            comp = self._device.GetComponent(idx).QueryInterface(iface)
            tags = self._tags(comp)
            comp_id = str(comp.GetId())
            if kind == MOTION:
                found = _SEGMENT_PATTERN.findall(comp_id)
                name = found[0] if found else comp_id
                this_kind = MOTION
            else:
                this_kind = EMG if any(t.startswith(EMG_TAG) for t in tags) else ANALOG
                if (this_kind == EMG and not include_emg) or (this_kind == ANALOG and not include_analog):
                    continue
                line = [t for t in tags if t.startswith("line.")]
                name = line[0] if line else (tags[0] if tags else comp_id)
            name = self._unique(name)
            self._components[name] = (comp, this_kind)
            self._device_names[name] = self._describe_devices(comp)
            self._source_ids[name] = ";".join([comp_id] + tags)
            line_tags = [t for t in tags if t.startswith("line.")]
            if line_tags:
                # The label typed in Noraxon's hardware setup (e.g. "Biceps"), if the SDK has one.
                friendly = self._friendly(line_tags[0])
                if friendly:
                    self._default_labels[name] = friendly
        self._device.SetComponentFilterTags("")

    def _friendly(self, tag: str) -> str:
        try:
            friendly = str(self._device.GetTagName(tag) or "").strip()
        except Exception:
            return ""
        return friendly if friendly and friendly != tag else ""

    def _tag_name(self, tag: str) -> str:
        try:
            friendly = str(self._device.GetTagName(tag) or "")
        except Exception:
            friendly = ""
        return f"{friendly} [{tag}]" if friendly and friendly != tag else tag

    def _describe_devices(self, comp) -> str:
        """Friendly names of the logical devices a component belongs to ("device." tags)."""
        devices = [t for t in self._tags(comp) if t.startswith("device.")]
        return ", ".join(self._tag_name(t) for t in devices)

    def device_summary(self) -> list[str]:
        """Every logical device in the selected Noraxon profile, with friendly names."""
        try:
            self._device.SetComponentFilterTags("")
            tags = self._device.GetTagsByPrefix("device.")
        except Exception:
            return []
        if isinstance(tags, str):
            tags = tags.split(";")
        return [self._tag_name(str(t)) for t in tags if str(t)]

    def _create_manager(self):
        import comtypes.client

        return comtypes.client.CreateObject(self._sdk.DeviceManager._reg_clsid_)

    # -- AcquisitionBackend ------------------------------------------------
    def connect(self, include_emg: bool = True, include_motion: bool = True,
                include_analog: bool = True) -> list[ChannelInfo]:
        self._sdk = _load_sdk()
        self._manager = self._create_manager()
        self._manager.Initialize(self._config_dir)
        self._manager.ClearLastErrorText()
        try:
            if not self._manager.Setup(self._parent_hwnd):
                raise RuntimeError("Noraxon hardware setup was cancelled.")
            self._device = self._manager.GetCurrentDevice()
            if include_emg or include_analog:
                self._add_components(EMG, include_emg, include_analog)
            if include_motion:
                self._add_components(MOTION, False, False)
            if not self._components:
                raise RuntimeError("No EMG or motion sensors found in the selected profile.")
        except RuntimeError:
            raise
        except Exception as exc:
            raise self._error(f"Could not connect to the device: {exc}") from exc
        self.channels = [self._info(name) for name in self._components]
        return self.channels

    def _info(self, name: str) -> ChannelInfo:
        comp, kind = self._components[name]
        units = {EMG: "µV", MOTION: "quaternion"}.get(kind, "")
        if kind != MOTION:
            try:
                units = comp.GetUnits() or units
            except Exception:
                pass
        try:
            # Only the granted rate after Activate() is authoritative.
            freq = float(comp.GetFrequency())
        except Exception:
            freq = float(self._desired.get(kind) or 0.0)
        return ChannelInfo(name, kind, freq, units, device=self._device_names.get(name, ""),
                           source_id=self._source_ids.get(name, ""),
                           default_label=self._default_labels.get(name, ""))

    def select(self, names: list[str]) -> list[ChannelInfo]:
        names = [n for n in names if n in self._components]
        if not names:
            raise RuntimeError("Select at least one channel.")
        if self._active and names == self._selected:
            return [self._info(n) for n in names]
        try:
            if self._active:
                self._device.Deactivate()
                self._active = False
            # Enable/Disable are counted by the SDK, so keep each component enabled once at most.
            for n in list(self._enabled):
                if n not in names:
                    self._components[n][0].Disable()
                    self._enabled.discard(n)
            for n in names:
                comp, kind = self._components[n]
                if n not in self._enabled:
                    comp.Enable()
                    self._enabled.add(n)
                comp.RecoveryEnable()
                if self._desired.get(kind):
                    comp.SetDesiredFrequency(float(self._desired[kind]))
            self._selected = names
            self._activate()
        except RuntimeError:
            raise
        except Exception as exc:
            raise self._error(f"Could not activate the device: {exc}") from exc
        self.channels = [self._info(n) for n in names]
        return self.channels

    def _activate(self) -> None:
        # The official examples start streaming with Activate() alone.
        self._device.Activate()
        self._active = True
        self._session = self._device.GetSession()
        self._recovery_started.clear()

    def start(self) -> None:
        if not self._selected:
            raise RuntimeError("No channels selected.")
        if not self._active:
            # A previous recording deactivated the device: activate again for a new session
            # (step 10 of the operating cycle in the AcquireCom documentation).
            try:
                self._activate()
            except Exception as exc:
                raise self._error(f"Could not activate the device: {exc}") from exc
        # Discard samples that arrived between activation and the user pressing Start.
        self.poll()

    def poll(self) -> dict[str, np.ndarray]:
        from comtypes.automation import VARIANT
        from comtypes.safearray import safearray_as_ndarray

        out: dict[str, np.ndarray] = {}
        try:
            state = self._device.Transfer()
            if not state & TRANSFER_DATA_READY:
                return out
            with safearray_as_ndarray:
                for name in self._selected:
                    comp, kind = self._components[name]
                    count = comp.GetQuantCount()
                    if count <= 0:
                        continue
                    shape = (3, count) if kind == MOTION else (count,)
                    buf = VARIANT(np.zeros(shape, dtype=np.float64))
                    comp.GetQuants(0, count, buf, 0)
                    data = np.array(buf.value, dtype=np.float64)
                    out[name] = data.reshape(3, -1).T if kind == MOTION else data.reshape(-1)
        except Exception as exc:
            raise self._error(f"Data transfer failed: {exc}") from exc
        return out

    def stop(self) -> None:
        if self._device is None or not self._active:
            return
        try:
            self._device.Stop()
        finally:
            self._device.Deactivate()
            self._active = False

    def recover(self, channel: str, start: int, count: int) -> np.ndarray | None:
        from comtypes.automation import VARIANT

        comp, kind = self._components[channel]
        try:
            if channel not in self._recovery_started:
                comp.RecoveryStart(self._session)
                self._recovery_started.add(channel)
            shape = (3, count) if kind == MOTION else (count,)
            buf = VARIANT(np.zeros(shape, dtype=np.float64))
            comp.RecoveryBlockAsk(int(start), int(count))
            comp.RecoveryBlockGet(buf, 0)
        except Exception as exc:
            raise self._error(f"Recovery failed for {channel}: {exc}") from exc
        data = np.array(buf.value, dtype=np.float64)
        return data.reshape(3, -1).T if kind == MOTION else data.reshape(-1)

    def close(self) -> None:
        try:
            self.stop()
        except Exception:
            pass
        self._components.clear()
        self._enabled.clear()
        self._selected = []
        self._device = self._manager = None
