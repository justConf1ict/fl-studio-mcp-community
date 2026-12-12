# EffectorIsCode

A Windows x64 VST3 effect. Each mixer insert runs its own Cmajor patch. The repository includes 25 JSON presets for drums, vocals, keys, bass, spatial effects, timing effects and mix buses. Each preset contains source code, parameter values, a wet/dry setting and UI metadata.

## Build a local copy

Install Git, Visual Studio 2022 with Desktop development with C++ and the Windows SDK, CMake 3.22 or newer, Node.js 24 with npm, and the Microsoft Edge WebView2 runtime. Run from a short local path to avoid Windows path limits.

```powershell
.\scripts\Build-EffectorIsCode.ps1
```

The build checks revisions and hashes in [Fetch-EffectorDeps.ps1](../scripts/Fetch-EffectorDeps.ps1), installs the locked UI dependencies, tests and builds the UI, then builds and tests the native plugin. The Release bundle is in `effector_is_code/build/EffectorIsCode_artefacts/Release/VST3/EffectorIsCode.vst3`. Keep the entire folder, including `CmajPerformer.dll`. This command leaves installed plugins alone.

A previous build configured for a 32-bit compiler host retains that choice. If the compiler exhausts memory, move the old `effector_is_code/build` directory aside and configure a fresh build. New build trees explicitly use the 64-bit host compiler.

## Audition before installing

Use the Python environment with `-WithVstProbe`. If you ran the [piano quick start](../README.md), try the first 15 seconds of that recording.

```powershell
.\.venv\Scripts\fl-agent.exe audition neo_jazz_rhodes_tape runs/FirstTake/mix.wav runs/FirstTake/tape.wav --mix 0.4 --end 15 --comparison-wav runs/FirstTake/compare.wav
```

The comparison plays dry, pauses for half a second and then plays the result. Matching attenuates the louder section using integrated loudness or RMS when available, with extra true-peak headroom. The separate processed WAV preserves the actual output level. Always use fresh output names. The source can be mono or stereo at 32–96 kHz. Choose 0.4–30 seconds including any space required for a delay tail. The default window is up to 10 seconds.

The MCP tool `audition_effector_preset` also accepts a `params` object. For example, use `{"tremDepth":12,"flutter":4,"tone":6100,"warmth":1.95}` with `neo_jazz_rhodes_tape`. This opens a disposable local VST3 instance. Set `EFFECTOR_VST3_BINARY` to a complete bundle if automatic discovery fails.

| Material | Starting point | What to check |
| --- | --- | --- |
| Piano and electric keys | `neo_jazz_rhodes_tape`, mix 0.4 | Attacks, pitch stability and low notes |
| Drum bus | `tight_jazz_drum_bus` | Snare transient and kick sustain |
| Lead vocal | `neo_soul_vocal_strip` | Sibilants and breath noise at equal level |
| Full mix | `neo_fusion_master_glue`, mix 0.65 | Kick punch, bass in mono and stereo width |
| Rhythmic edits | `akibare_tape_glitch_140` | Match the patch tempo to the passage |

## Install for FL Studio

When you are ready to install, save your work and close FL Studio yourself. The install switches refuse to replace an in-use bundle while FL is running.

```powershell
.\scripts\Build-EffectorIsCode.ps1 -InstallToUserVst3
```

For a system-wide install, run PowerShell as administrator and use `-InstallToSystemVst3` instead. In FL Studio, open **Options → Manage Plugins → Find installed plugins**, then add EffectorIsCode to a mixer slot. Give instances distinct labels. Verify the selected instance before deploying code. Save a project copy and reopen it to verify recall.

Only run trusted patches. Keep the local instance discovery directory and the tokens inside it private. A successful offline audition cannot confirm an insert's automation, routing or sidechain input in FL Studio.

## Licensing

Original code in [effector_is_code](../effector_is_code/) uses [AGPL-3.0-only](../effector_is_code/LICENSE). The original standalone preset files under [presets/effector_is_code](../presets/effector_is_code/) use the [root MIT license](../LICENSE). Third-party dependencies are fetched separately. Review [JUCE 8.0.6](https://github.com/juce-framework/JUCE/blob/8.0.6/LICENSE.md), [Cmajor 1.0.3209](https://github.com/cmajor-lang/cmajor/blob/1.0.3209/LICENSE.md) and the other dependencies' terms before distributing a build.
