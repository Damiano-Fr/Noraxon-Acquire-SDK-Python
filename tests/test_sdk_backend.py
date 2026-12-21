"""SdkBackend against a fake Easy2.AcquireCom, so the COM call sequence is tested off Windows."""

import types

import pytest

from noraxon_recorder import sdk_backend
from noraxon_recorder.backend import ANALOG, EMG, MOTION
from noraxon_recorder.sdk_backend import SdkBackend


class FakeComponent:
    def __init__(self, comp_id, tags, freq):
        self._id, self._tags, self._freq = comp_id, tags, freq
        self.enabled = 0
        self.active = False

    def QueryInterface(self, _iface):
        return self

    def GetId(self):
        return self._id

    def GetTags(self):
        return tuple(self._tags)

    def GetUnits(self):
        return "uV" if any(t.startswith("type.input.analog.emg") for t in self._tags) else "g"

    def GetFrequency(self):
        # Like the real SDK, the granted rate is only available after activation.
        if not self.active:
            raise OSError("not available in the current state")
        return self._freq

    def Enable(self):
        self.enabled += 1

    def Disable(self):
        self.enabled -= 1

    def RecoveryEnable(self):
        return True

    def SetDesiredFrequency(self, f):
        pass


class FakeDevice:
    def __init__(self, comps):
        self.comps = comps
        self.filter = ""
        self.activations = 0

    def SetComponentFilterTags(self, f):
        self.filter = f

    def _visible(self):
        return [c for c in self.comps
                if not self.filter or any(t.startswith(self.filter) for t in c._tags)]

    def GetComponentCount(self):
        return len(self._visible())

    def GetComponent(self, i):
        return self._visible()[i]

    def GetTagName(self, tag):
        return {"device.ultium": "Ultium", "line.noraxon_g3_240eb": "Biceps"}.get(tag, tag)

    def GetTagsByPrefix(self, prefix):
        return tuple(sorted({t for c in self.comps for t in c._tags if t.startswith(prefix)}))

    def Activate(self):
        self.activations += 1
        for c in self.comps:
            c.active = c.enabled > 0

    def GetSession(self):
        return "session-1"

    def Stop(self):
        pass

    def Deactivate(self):
        for c in self.comps:
            c.active = False


class FakeManager:
    def __init__(self, device):
        self.device = device

    def Initialize(self, _dir):
        pass

    def ClearLastErrorText(self):
        pass

    def GetLastErrorText(self):
        return ""

    def Setup(self, _hwnd):
        return True

    def GetCurrentDevice(self):
        return self.device


def _profile():
    comps = []
    for serial in ("240ec", "240ed", "240eb"):
        comps.append(FakeComponent(f"emg.{serial}", [f"line.noraxon_g3_{serial}", "type.input.analog.emg",
                                                     "device.ultium"], 2000.0))
        comps.append(FakeComponent(f"acc.{serial}", [f"line.noraxon_g3_{serial}.acc.x",
                                                     "type.input.analog.accel", "device.ultium"], 200.0))
    comps.append(FakeComponent("line.human.pelvis;x", ["line.human.pelvis", "type.input.motion.rot",
                                                        "device.demo"], 100.0))
    return FakeDevice(comps)


@pytest.fixture
def backend(monkeypatch):
    device = _profile()
    fake_sdk = types.SimpleNamespace(IAnalogInput=object, IMotionInput=object)
    monkeypatch.setattr(sdk_backend, "_load_sdk", lambda: fake_sdk)
    monkeypatch.setattr(SdkBackend, "_create_manager", lambda self: FakeManager(device))
    b = SdkBackend(desired_emg_freq=2000)
    b.fake_device = device
    return b


def test_connect_lists_emg_analog_and_motion_without_activating(backend):
    chans = backend.connect(True, True, include_analog=True)
    kinds = {c.name: c.kind for c in chans}
    assert kinds["line.noraxon_g3_240ec"] == EMG
    assert kinds["line.noraxon_g3_240ec.acc.x"] == ANALOG
    assert kinds["pelvis"] == MOTION
    assert backend.fake_device.activations == 0
    assert "Ultium" in next(c for c in chans if c.kind == EMG).device
    labels = {c.name: c.default_label for c in chans}
    assert labels["line.noraxon_g3_240eb"] == "Biceps"  # label from the hardware setup
    assert labels["line.noraxon_g3_240ec"] == ""


def test_select_enables_only_chosen_and_reports_granted_rates(backend):
    backend.connect(True, True, include_analog=True)
    active = backend.select(["line.noraxon_g3_240ec", "line.noraxon_g3_240ec.acc.x"])
    assert {c.name: c.sampling_freq for c in active} == {
        "line.noraxon_g3_240ec": 2000.0, "line.noraxon_g3_240ec.acc.x": 200.0}
    enabled = {c._id for c in backend.fake_device.comps if c.enabled}
    assert enabled == {"emg.240ec", "acc.240ec"}

    backend.stop()
    backend.select(["line.noraxon_g3_240ed"])  # change selection after a recording
    enabled = {c._id: c.enabled for c in backend.fake_device.comps if c.enabled}
    assert enabled == {"emg.240ed": 1}


def test_connect_without_analog(backend):
    chans = backend.connect(True, False, include_analog=False)
    assert {c.kind for c in chans} == {EMG}
