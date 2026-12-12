# Real VST3 parameter and audio probe

Use the standalone probe to inspect a VST3's parameter names, display units, preset identity or audio response in a temporary instance. For the instance open in FL, use the [controller](controller-api.md). [Pedalboard VST3 API](https://spotify.github.io/pedalboard/reference/pedalboard.html)

Run `.\scripts\Install.ps1 -WithVstProbe` to install the optional host. For plugin-only use, add `-OfflineOnly`. For plugins outside Windows Common Files, set the semicolon-separated `FL_AGENT_VST3_ROOTS`. Give each audition a new filename.

## Select LABS Soft Piano once

Run this from the project root. Choose **Soft Piano** in the opened plugin's native preset browser and close the editor. Audition the resulting WAV.

```powershell
.\scripts\probe-vst.ps1 -Plugin 'C:\Program Files\Common Files\VST3\Spitfire Audio\LABS.vst3' -CapturePreset 'SoftPiano.vstpreset' -ExpectedPreset 'Soft Piano' -OutputWav 'SoftPiano.wav' -Timeout 600
```

Subsequent calls can recall that verified preset without opening the editor.

```powershell
.\scripts\probe-vst.ps1 -Plugin 'C:\Program Files\Common Files\VST3\Spitfire Audio\LABS.vst3' -Preset 'SoftPiano.vstpreset' -ExpectedPreset 'Soft Piano' -Query expression -Changes '{"expression":0.7}' -OutputWav 'SoftPianoQuiet.wav'
```

Choose a vendor-native `.zpreset` inside LABS first and capture it as a `.vstpreset`. Verify the expected patch on recall.

## Inspect and audition Serum

```powershell
.\scripts\probe-vst.ps1 -Plugin 'C:\Program Files\Common Files\VST3\Serum.vst3' -Query cutoff
.\scripts\probe-vst.ps1 -Plugin 'C:\Program Files\Common Files\VST3\Serum.vst3' -Query master -Changes '{"mastervol":0.45}' -OutputWav 'MySerumAudition.wav'
```

Vendor patch names may be opaque. To run the real Windows stdio test, set `FL_AGENT_TEST_LABS_VST3` to the installed LABS path and run `python -m pytest tests/test_vst_probe.py::test_real_stdio_labs_parameter_and_audio -q`.
